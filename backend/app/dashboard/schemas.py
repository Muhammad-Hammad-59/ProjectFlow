"""Response models for the project dashboard and the workspace dashboard."""
import datetime as dt
import uuid

from pydantic import BaseModel

from app.tasks.schemas import TaskStatus


class ProgressOut(BaseModel):
    """Counted tasks: not deleted and without subtasks, milestones included."""

    done: int
    total: int


class ByStatusOut(BaseModel):
    todo: int
    in_progress: int
    in_review: int
    done: int


class OverdueTaskOut(BaseModel):
    id: uuid.UUID
    number: int
    title: str
    owner_id: uuid.UUID | None
    owner_name: str | None
    scheduled_end: dt.date
    days_late: int  # working days from its end to today; at least 1


class PersonCountOut(BaseModel):
    """One row of tasks per person. `user_id` null is the Unassigned row."""

    user_id: uuid.UUID | None
    full_name: str | None
    open: int
    overdue: int
    done: int


class ProjectDashboardOut(BaseModel):
    today: dt.date  # in the workspace's time zone
    progress: ProgressOut
    by_status: ByStatusOut
    overdue_count: int
    overdue: list[OverdueTaskOut]  # the 20 that ended first
    people: list[PersonCountOut]  # by name; Unassigned is last, and only there if it has tasks
    all_done: bool  # at least one task, and none open


class ProjectSummaryOut(BaseModel):
    id: uuid.UUID
    key: str
    name: str
    progress: ProgressOut
    overdue_count: int
    projected_end_date: dt.date | None
    target_end_date: dt.date
    late_by_days: int | None


class MyTaskOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    key: str  # "WEB-12"
    title: str
    status: TaskStatus
    scheduled_end: dt.date | None
    overdue: bool


class WorkspaceDashboardOut(BaseModel):
    today: dt.date
    projects: list[ProjectSummaryOut]  # active projects the caller can see, by name
    my_open_count: int
    my_overdue_count: int
    my_tasks: list[MyTaskOut]  # the caller's 10 open tasks that end first
