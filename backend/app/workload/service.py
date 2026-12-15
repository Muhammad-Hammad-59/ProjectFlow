"""Workload: each person's planned hours per day, from the dates the engine saved.

Nothing here calculates a date. Each task's hours are shared over its saved start to end by
`daily_hours()` in app/scheduling (the only code that calls the engine), with the workspace
calendar, so the Workload and Timeline agree.

Only projects the caller can see are counted, so totals never reveal work in hidden projects.
Imports app/projects and app/scheduling; never app/team or the tasks service.
"""
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session, aliased

from app.db.models import Holiday, Membership, Project, ProjectMember, Task, User
from app.projects.access import effective_role, get_project, visible_projects
from app.scheduling.service import daily_hours, load_calendar
from app.workload.schemas import (
    CellOut,
    DayHoursOut,
    DayOut,
    RowOut,
    WorkloadOut,
    WorkloadQuery,
    WorkloadTaskOut,
)

OWNER_ROLES = frozenset({"admin", "manager", "member"})  # project roles that can own tasks


# ---------- loading ----------

def _counted(project: Project, caller: Membership):
    """Open leaf tasks with dates, in this project or an active one the caller can see.
    Parents are left out (their subtasks carry the hours) and so are milestones (no hours)."""
    child = aliased(Task)
    visible = visible_projects(caller).where(Project.archived_at.is_(None)).with_only_columns(Project.id)
    return select(Task).where(
        Task.workspace_id == project.workspace_id,
        Task.deleted_at.is_(None), Task.status != "done", Task.kind == "task",
        Task.scheduled_start.is_not(None), Task.scheduled_end.is_not(None),
        ~exists().where(child.parent_id == Task.id, child.deleted_at.is_(None)),
        # This project counts even when archived, so its own tab isn't empty.
        or_(Task.project_id == project.id, Task.project_id.in_(visible)),
    )


def _row_people(db: Session, project: Project) -> dict[uuid.UUID, str]:
    """{user id: name}: the project's managers and members, plus anyone owning an open task in
    it (admins have no project roles). Viewers can't own tasks, so they get no row."""
    people = {}
    for user_id, name, ws_role, role in db.execute(
        select(User.id, User.full_name, Membership.role, ProjectMember.role)
        .join(Membership, (Membership.user_id == User.id) & (Membership.workspace_id == project.workspace_id))
        .join(ProjectMember, (ProjectMember.user_id == User.id) & (ProjectMember.project_id == project.id))
    ):
        if effective_role(ws_role, role) in OWNER_ROLES:
            people[user_id] = name
    owners = select(Task.owner_id).where(
        Task.project_id == project.id, Task.deleted_at.is_(None), Task.status != "done",
        Task.owner_id.is_not(None))
    people.update({user_id: name for user_id, name in db.execute(
        select(User.id, User.full_name).where(User.id.in_(owners)))})
    return people


# ---------- the view ----------

def workload(db: Session, caller: Membership, project_id: uuid.UUID, query: WorkloadQuery) -> WorkloadOut:
    project = get_project(db, caller, project_id)
    cal = load_calendar(db, project.workspace_id)
    people = _row_people(db, project)
    rows = db.execute(
        _counted(project, caller)
        .add_columns(Project.key).join(Project, Project.id == Task.project_id)
        .where(Task.scheduled_start <= query.end, Task.scheduled_end >= query.start,
               or_(Task.owner_id.in_(people), (Task.owner_id.is_(None)) & (Task.project_id == project.id)))
        .order_by(Task.scheduled_start, Project.key, Task.number)
    ).all()

    totals: dict[uuid.UUID | None, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    tasks = []
    for task, key in rows:
        shares = {day: hours for day, hours in daily_hours(task, cal).items() if query.start <= day <= query.end}
        for day, hours in shares.items():
            totals[task.owner_id][day] += hours
        tasks.append(WorkloadTaskOut(
            id=task.id, project_id=task.project_id, key=f"{key}-{task.number}", title=task.title,
            owner_id=task.owner_id, status=task.status, estimate=float(task.estimate),
            estimate_unit=task.estimate_unit, scheduled_start=task.scheduled_start,
            scheduled_end=task.scheduled_end, this_project=task.project_id == project.id,
            hours=[DayHoursOut(day=day, hours=_number(hours)) for day, hours in sorted(shares.items())],
        ))

    limit = cal.hours_per_day
    holidays = {day: name for day, name in db.execute(select(Holiday.holiday_date, Holiday.name).where(
        Holiday.workspace_id == project.workspace_id,
        Holiday.holiday_date.between(query.start, query.end)))}
    days = [query.start + timedelta(days=n) for n in range((query.end - query.start).days + 1)]
    return WorkloadOut(
        limit=float(limit), start=query.start, end=query.end,
        days=[DayOut(day=d, working=cal.calendar.is_working_day(d), holiday=holidays.get(d)) for d in days],
        people=[_row(user_id, name, totals[user_id], limit)
                for user_id, name in sorted(people.items(), key=lambda item: (item[1].casefold(), str(item[0])))],
        unassigned=_row(None, None, totals[None], None),
        tasks=tasks,
    )


def _row(user_id: uuid.UUID | None, name: str | None, by_day: dict[date, Decimal],
         limit: Decimal | None) -> RowOut:
    """Exact sums decide `over`; only the output is rounded."""
    return RowOut(
        user_id=user_id, full_name=name,
        cells=[CellOut(day=day, hours=_number(hours), over=limit is not None and hours > limit)
               for day, hours in sorted(by_day.items())],
        total=_number(sum(by_day.values(), Decimal(0))),
    )


def _number(hours: Decimal) -> float:
    return float(round(hours, 2))
