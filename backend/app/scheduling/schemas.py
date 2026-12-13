"""Request and response models for previews: what a change would do to the plan, before saving."""
import datetime as dt
import uuid

from pydantic import BaseModel, ConfigDict

from app.projects.schemas import ProjectDate

# The task preview's input is TaskPreviewIn in app/tasks/schemas.py, next to the edit's fields.
# Projects use this file, so it must not import app/tasks.


class StartPreviewIn(BaseModel):
    """A new start date. The project form can change the target at the same time, which only
    changes the late warning."""

    model_config = ConfigDict(extra="forbid")

    start_date: ProjectDate
    target_end_date: ProjectDate | None = None


class MovedTaskOut(BaseModel):
    id: uuid.UUID
    key: str
    title: str
    old_start: dt.date
    old_end: dt.date
    new_start: dt.date
    new_end: dt.date
    was_critical: bool
    is_critical: bool


class PreviewOut(BaseModel):
    """Before and after. Ends are null while nothing takes any time, and late gaps are null
    unless the project ends after its target."""

    project_end: dt.date | None
    new_project_end: dt.date | None
    target_end_date: dt.date
    new_target_end_date: dt.date
    late_by_days: int | None  # working days after the target
    new_late_by_days: int | None
    moved: list[MovedTaskOut]  # tasks whose start or end would change, by new start
    critical_changed: bool  # any task would join or leave the critical path
