"""Request and response models for projects."""
import datetime as dt
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

# PostgreSQL text can't store the NUL character. Refusing it here gives a 422, not a 500.
NO_NUL = r"^[^\x00]*$"


def _clean_key(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


# Not to_upper=True: Pydantic checks the pattern first, so it would refuse "web".
ProjectKey = Annotated[str, BeforeValidator(_clean_key), Field(pattern=r"^[A-Z][A-Z0-9]{1,9}$")]
ProjectName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=NO_NUL),
]
ProjectRole = Literal["manager", "member", "viewer"]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=NO_NUL)]
# Keeps the scheduling engine's calendar far from the last date Python can show.
ProjectDate = Annotated[dt.date, Field(ge=dt.date(2000, 1, 1), le=dt.date(2100, 12, 31))]


class ProjectCreate(BaseModel):
    """The database checks the date order (409), so create and edit can share one rule."""

    name: ProjectName
    key: ProjectKey
    description: Description | None = None
    start_date: ProjectDate
    target_end_date: ProjectDate


class ProjectUpdate(BaseModel):
    """Send `version` as it was loaded, plus the fields to change. Null means no change,
    and an empty description clears it.

    Extra fields are refused, so trying to change the key fails instead of being ignored.
    """

    model_config = ConfigDict(extra="forbid")

    version: Annotated[int, Field(ge=1)]
    name: ProjectName | None = None
    description: Description | None = None
    start_date: ProjectDate | None = None
    target_end_date: ProjectDate | None = None


class ProjectPersonUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: ProjectRole


class ProjectPersonOut(BaseModel):
    user_id: uuid.UUID
    full_name: str
    role: ProjectRole  # what they can do now, which can be less than their saved role


class ProjectOut(BaseModel):
    id: uuid.UUID
    key: str
    name: str
    description: str | None
    start_date: dt.date
    target_end_date: dt.date
    projected_end_date: dt.date | None  # the latest task end; null while no task takes any time
    late_by_days: int | None  # working days after the target; null unless it ends after it
    # Today in the workspace's time zone: a task is overdue when it's open and ends before this.
    # From the server, so the List, Board and dashboard never use the browser's clock.
    today: dt.date
    archived_at: dt.datetime | None
    version: int
    people: list[ProjectPersonOut]  # without admins, who have full access to every project
    # These are about the caller, and stay the same when the project is archived, so the UI
    # can offer Restore. They only decide what the UI shows: the server still checks every write.
    my_role: Literal["admin", "manager", "member", "viewer"]
    can_manage: bool
