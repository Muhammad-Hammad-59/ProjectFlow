"""Dashboards: a project's progress, overdue tasks and tasks per person, and a summary of every
active project the caller can see.

A read: no locks, nothing saved. Counted tasks are those not deleted and without subtasks, so
a parent and its subtasks aren't counted twice; milestones count. A task is overdue when it's
open and its saved end is before today in the workspace's time zone (`workspace_today()`, the
same "today" as the late check). Nothing here calculates a date.

Imports app/projects and app/scheduling; never app/team or the tasks service.
"""
import uuid
from collections import Counter
from datetime import UTC, date, datetime

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, aliased

from app.dashboard.schemas import (
    ByStatusOut,
    MyTaskOut,
    OverdueTaskOut,
    PersonCountOut,
    ProgressOut,
    ProjectDashboardOut,
    ProjectSummaryOut,
    WorkspaceDashboardOut,
)
from app.db.models import Membership, Project, Task, User
from app.projects.access import get_project, task_owners, visible_projects
from app.scheduling.service import WorkCalendar, late_by_days, load_calendar, workspace_today

OVERDUE_SHOWN = 20
MY_TASKS_SHOWN = 10


def _now() -> datetime:
    """The current moment. Tests replace it to check both sides of midnight."""
    return datetime.now(UTC)


def _counted():
    """Tasks the dashboards count: not deleted, without live subtasks."""
    child = aliased(Task)
    return Task.deleted_at.is_(None), ~exists().where(child.parent_id == Task.id, child.deleted_at.is_(None))


def _days_late(end: date, today: date, cal: WorkCalendar) -> int:
    """Working days after its end, up to today. 0 on a weekend just after a Friday end."""
    return late_by_days(today, end, cal) or 0


# ---------- one project ----------

def project_dashboard(db: Session, caller: Membership, project_id: uuid.UUID) -> ProjectDashboardOut:
    project = get_project(db, caller, project_id)
    today = workspace_today(db, project.workspace_id, _now())
    tasks = db.execute(
        select(Task.id, Task.number, Task.title, Task.status, Task.owner_id, Task.scheduled_end)
        .where(Task.project_id == project.id, *_counted())
        .order_by(Task.scheduled_end.nulls_last(), Task.number)
    ).all()

    def overdue(t) -> bool:
        return t.status != "done" and t.scheduled_end is not None and t.scheduled_end < today

    late = [t for t in tasks if overdue(t)]
    names = task_owners(db, project)
    others = {t.owner_id for t in tasks if t.owner_id is not None} - names.keys()
    if others:  # admins, or people who lost their role since: the task still counts for them
        names.update({user_id: name for user_id, name in db.execute(
            select(User.id, User.full_name).where(User.id.in_(others)))})

    open_, done, overdue_by = Counter(), Counter(), Counter()
    for t in tasks:
        (done if t.status == "done" else open_)[t.owner_id] += 1
        if overdue(t):
            overdue_by[t.owner_id] += 1

    def row(user_id: uuid.UUID | None, name: str | None) -> PersonCountOut:
        return PersonCountOut(user_id=user_id, full_name=name, open=open_[user_id],
                              overdue=overdue_by[user_id], done=done[user_id])

    people = [row(user_id, name) for user_id, name in
              sorted(names.items(), key=lambda item: (item[1].casefold(), str(item[0])))]
    if open_[None] or done[None]:
        people.append(row(None, None))

    cal = load_calendar(db, project.workspace_id) if late else None
    statuses = Counter(t.status for t in tasks)
    return ProjectDashboardOut(
        today=today,
        progress=ProgressOut(done=statuses["done"], total=len(tasks)),
        by_status=ByStatusOut(**{s: statuses[s] for s in ("todo", "in_progress", "in_review", "done")}),
        overdue_count=len(late),
        overdue=[OverdueTaskOut(
            id=t.id, number=t.number, title=t.title, owner_id=t.owner_id, owner_name=names.get(t.owner_id),
            scheduled_end=t.scheduled_end, days_late=_days_late(t.scheduled_end, today, cal),
        ) for t in late[:OVERDUE_SHOWN]],
        people=people,
        all_done=bool(tasks) and statuses["done"] == len(tasks),
    )


# ---------- the workspace ----------

def workspace_dashboard(db: Session, caller: Membership) -> WorkspaceDashboardOut:
    """Only active projects the caller can see: hidden ones aren't listed or counted."""
    today = workspace_today(db, caller.workspace_id, _now())
    projects = list(db.scalars(visible_projects(caller).where(Project.archived_at.is_(None))
                               .order_by(Project.name, Project.id)))
    ids = [p.id for p in projects]
    is_open = Task.status != "done"
    is_overdue = is_open & (Task.scheduled_end < today)
    counts = {project_id: (total, done, late) for project_id, total, done, late in db.execute(
        select(Task.project_id, func.count(),
               func.count().filter(Task.status == "done"), func.count().filter(is_overdue))
        .where(Task.project_id.in_(ids), *_counted())
        .group_by(Task.project_id))} if ids else {}

    cal = None
    if any(p.projected_end_date and p.projected_end_date > p.target_end_date for p in projects):
        cal = load_calendar(db, caller.workspace_id)
    summaries = []
    for p in projects:
        total, done, late = counts.get(p.id, (0, 0, 0))
        summaries.append(ProjectSummaryOut(
            id=p.id, key=p.key, name=p.name, progress=ProgressOut(done=done, total=total),
            overdue_count=late, projected_end_date=p.projected_end_date, target_end_date=p.target_end_date,
            late_by_days=late_by_days(p.projected_end_date, p.target_end_date, cal) if cal else None,
        ))

    mine = (Task.owner_id == caller.user_id, Task.project_id.in_(ids), is_open, *_counted())
    my_open, my_overdue = db.execute(
        select(func.count(), func.count().filter(is_overdue)).where(*mine)).one() if ids else (0, 0)
    keys = {p.id: p.key for p in projects}
    my_tasks = db.execute(
        select(Task.id, Task.project_id, Task.number, Task.title, Task.status, Task.scheduled_end)
        .where(*mine).order_by(Task.scheduled_end.nulls_last(), Task.project_id, Task.number)
        .limit(MY_TASKS_SHOWN)
    ).all() if ids else []
    return WorkspaceDashboardOut(
        today=today, projects=summaries, my_open_count=my_open, my_overdue_count=my_overdue,
        my_tasks=[MyTaskOut(
            id=t.id, project_id=t.project_id, key=f"{keys[t.project_id]}-{t.number}", title=t.title,
            status=t.status, scheduled_end=t.scheduled_end,
            overdue=t.scheduled_end is not None and t.scheduled_end < today,
        ) for t in my_tasks],
    )
