"""Working out a project's dates, slack and critical path: the only code that calls the engine.

`plan()` is the one calculation. `recalculate()` saves its result, and `preview()` runs it on a
proposed change without saving anything, so what people see before saving is what gets saved.

Saved dates never change a task's or project's `version`. They're written with Core updates,
so a recalculation can't make someone's open form out of date.

Lock order: projects (in id order), memberships, then `lock_schedule()` for tasks, then other
changes. Tasks, projects and workspaces all use this file, so it imports none of them.
"""
import logging
import math
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy import bindparam, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.db.activity import json_safe, log_activity
from app.db.models import Dependency, Holiday, Project, Task, User, Workspace
from app.notifications.send import notify
from app.scheduling.schemas import MovedTaskOut, PreviewOut
from engine import (
    Calendar,
    CycleError,
    Link,
    TaskSchedule,
    schedule,
    spread_hours,
    summarize,
    working_days_between,
)
from engine import Task as EngineTask  # the name clashes with the Task model

log = logging.getLogger(__name__)

# ---------- calendar and durations ----------

@dataclass(frozen=True)
class WorkCalendar:
    calendar: Calendar
    hours_per_day: Decimal


def load_calendar(db: Session, workspace_id: uuid.UUID) -> WorkCalendar:
    """The workspace's working days and holidays, as the engine wants them. Read with a query,
    not from a loaded workspace, so a change this request has just made is included."""
    working_days, hours_per_day = db.execute(
        select(Workspace.working_days, Workspace.hours_per_day).where(Workspace.id == workspace_id)).one()
    holidays = db.scalars(select(Holiday.holiday_date).where(Holiday.workspace_id == workspace_id))
    # The database stores ISO weekdays (1 = Monday); the engine uses date.weekday() (0 = Monday).
    weekdays = frozenset(day - 1 for day in working_days)
    return WorkCalendar(Calendar(working_weekdays=weekdays, holidays=frozenset(holidays)), hours_per_day)


def local_today(timezone: str, now: datetime) -> date:
    """The date in a workspace's time zone at `now` (an aware datetime). Overdue tasks, the late
    check and `ProjectOut.today` all use it, so they agree on "today". An unknown zone counts
    as UTC (the default), so one bad value can't stop the late check for every workspace."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("Unknown workspace time zone %r; using UTC", timezone)
        zone = ZoneInfo("UTC")
    return now.astimezone(zone).date()


def workspace_today(db: Session, workspace_id: uuid.UUID, now: datetime) -> date:
    return local_today(db.scalar(select(Workspace.timezone).where(Workspace.id == workspace_id)), now)


def duration(task: "Task | PlanTask", hours_per_day: Decimal) -> int:
    """Whole working days. Milestones take 0. Anything shorter than a day, even no estimate,
    takes 1, so every task shows up on the plan."""
    if task.kind == "milestone":
        return 0
    days = task.estimate if task.estimate_unit == "days" else task.estimate / hours_per_day
    return max(1, math.ceil(days))


def daily_hours(task: Task, cal: WorkCalendar) -> dict[date, Decimal]:
    """A scheduled task's hours on each working day from its saved start to end, shared evenly.
    A days estimate counts `hours_per_day` per day; no estimate gives 0 on each day."""
    hours = task.estimate if task.estimate_unit == "hours" else task.estimate * cal.hours_per_day
    return spread_hours(task.scheduled_start, task.scheduled_end, hours, cal.calendar)


# ---------- locks ----------

def lock_workspace_projects(db: Session, workspace_id: uuid.UUID) -> list[Project]:
    """Lock every project in the workspace, archived ones too, in id order: the first step of a
    calendar change. Archived ones are locked so a restore at the same moment waits, and then
    reads the new calendar."""
    return list(db.scalars(
        select(Project).where(Project.workspace_id == workspace_id, Project.is_template.is_(False))
        .order_by(Project.id)
        # FOR NO KEY UPDATE, like lock_project(), so log rows for these projects aren't blocked.
        .with_for_update(key_share=True).execution_options(populate_existing=True)
    ))


def lock_schedule(db: Session, projects: Sequence[Project]) -> dict[uuid.UUID, list[Task]]:
    """Lock every live task in these projects, before a write that recalculates their dates.
    Lock the projects and memberships first.

    One query, in id order across all the projects. Losing access unassigns someone's tasks in
    id order without locking projects, so any other order could deadlock with it.
    """
    by_project: dict[uuid.UUID, list[Task]] = {p.id: [] for p in projects}
    if not projects:
        return by_project
    tasks = db.scalars(
        select(Task).where(Task.project_id.in_(by_project), Task.deleted_at.is_(None))
        .order_by(Task.id).with_for_update(key_share=True).execution_options(populate_existing=True)
    )
    for task in tasks:
        by_project[task.project_id].append(task)
    return by_project


# ---------- the calculation ----------

@dataclass(frozen=True)
class PlanTask:
    """What the calculation reads from a task. A copy, so a preview can change it without
    touching the loaded task, which the session would save."""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    number: int
    title: str
    kind: str
    estimate: Decimal
    estimate_unit: str
    not_before: date | None  # `start_no_earlier_than`; only tasks without subtasks use it

    @classmethod
    def of(cls, t: Task) -> "PlanTask":
        return cls(t.id, t.parent_id, t.number, t.title, t.kind, t.estimate, t.estimate_unit,
                   t.start_no_earlier_than)


class _Unset:
    """No change to a field where None has a meaning (None clears the date)."""


UNSET = _Unset()


@dataclass(frozen=True)
class TaskChange:
    """A proposed change to one task's estimate, unit, kind or "don't start before" date. None
    means no change, except that a None date clears it; leave the date out (UNSET) to keep it.
    Check it with the same rules as the save first (`check_schedule_change()` in
    app/tasks/service.py)."""

    task_id: uuid.UUID
    estimate: Decimal | None = None
    estimate_unit: str | None = None
    kind: str | None = None
    start_no_earlier_than: date | None | _Unset = UNSET


@dataclass(frozen=True)
class Plan:
    tasks: dict[uuid.UUID, TaskSchedule]  # every task given, parents included
    project_end: date | None  # None when nothing takes any time


def _loop_message(
    project: Project, tasks: dict[uuid.UUID, PlanTask], cycle: Sequence[uuid.UUID], first: uuid.UUID | None,
) -> str:
    """"Can't link: WEB-4 Test → WEB-2 Build → WEB-1 Design → WEB-4 Test would form a loop.",
    read as "Test waits for Build, which waits for Design, which waits for Test"."""
    path = list(reversed(cycle))[:-1]  # the engine follows successors; people read "waits for"
    if first in path:
        at = path.index(first)
        path = path[at:] + path[:at]
    names = " → ".join(f"{project.key}-{tasks[i].number} {tasks[i].title}" for i in [*path, path[0]])
    return f"Can't link: {names} would form a loop."


def plan(
    project: Project, tasks: Sequence[Task], links: Iterable[tuple[uuid.UUID, uuid.UUID]],
    cal: WorkCalendar, *, start: date | None = None, change: TaskChange | None = None,
    loop_from: uuid.UUID | None = None,
) -> Plan:
    """The one calculation, for saving and for previews. `tasks` are the project's live tasks,
    `links` (predecessor, successor) pairs, `start` replaces the project's start date, and
    `change` changes one task, without changing the task itself.

    Only leaf tasks go to the engine. A parent gets its subtasks' summary. 409 with the loop's
    task keys and titles if the links form one, starting from `loop_from` if it's in the loop.
    """
    items = [PlanTask.of(t) for t in tasks]
    if change is not None:
        proposed = {f: v for f in ("estimate", "estimate_unit", "kind")
                    if (v := getattr(change, f)) is not None}
        if not isinstance(change.start_no_earlier_than, _Unset):
            proposed["not_before"] = change.start_no_earlier_than
        items = [replace(t, **proposed) if t.id == change.task_id else t for t in items]
    tasks = items
    by_id = {t.id: t for t in tasks}
    children: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for t in tasks:
        if t.parent_id in by_id:
            children[t.parent_id].append(t.id)
    leaves = [t for t in tasks if t.id not in children]
    durations = {t.id: duration(t, cal.hours_per_day) for t in leaves}
    # Links only join leaves. Anything else is ignored, so a bad row can't break every write.
    edges = [Link(a, b) for a, b in links if a in durations and b in durations]
    try:
        result = schedule([EngineTask(id=i, duration=d, not_before=by_id[i].not_before)
                           for i, d in durations.items()], edges,
                          start or project.start_date, cal.calendar)
    except CycleError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, _loop_message(project, by_id, e.cycle, loop_from)) from None
    except OverflowError:  # a long chain of very long tasks runs past the year 9999
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This plan would end after the year 9999. Shorten some estimates.") from None
    out = dict(result.tasks)
    for parent_id, child_ids in children.items():
        out[parent_id] = summarize(out[i] for i in child_ids)
    takes_time = any(d > 0 for d in durations.values())
    return Plan(out, result.project_end if takes_time else None)


# ---------- saving ----------

DATE_FIELDS = ("scheduled_start", "scheduled_end", "slack_days", "is_critical")


def recalculate(
    db: Session, actor: User, project: Project, *, request_id: uuid.UUID, cal: WorkCalendar | None = None,
) -> None:
    """Calculate the project's dates again and save every change, plus its projected end.

    The caller must hold the project's lock and `lock_schedule()` for it, and flush its own
    changes first. Logs one `rescheduled` row per task whose start or end moved, with the
    request_id of the change that caused it. Slack and critical flags aren't logged.
    Tells the owners of open tasks that moved, one notification each (`_notify_moved()`).
    """
    tasks = list(db.scalars(select(Task).where(Task.project_id == project.id, Task.deleted_at.is_(None))
                            .order_by(Task.id)))
    links = db.execute(select(Dependency.predecessor_id, Dependency.successor_id)
                       .where(Dependency.project_id == project.id)).all()
    result = plan(project, tasks, links, cal or load_calendar(db, project.workspace_id))

    rows, moved = [], []
    for t in tasks:
        s = result.tasks[t.id]
        new = dict(zip(DATE_FIELDS, (s.start, s.end, s.slack, s.is_critical), strict=True))
        if all(getattr(t, f) == v for f, v in new.items()):
            continue
        if (t.scheduled_start, t.scheduled_end) != (s.start, s.end):
            if t.scheduled_start is not None and t.status != "done" and t.owner_id is not None:
                moved.append((t, t.scheduled_start, t.scheduled_end))  # a new task isn't "moved"
            log_activity(db, t.workspace_id, actor, "task", t.id, "rescheduled", {
                f: {"old": json_safe(getattr(t, f)), "new": json_safe(new[f])}
                for f in ("scheduled_start", "scheduled_end")
            }, project_id=project.id, task_id=t.id, request_id=request_id)
        rows.append({"row_id": t.id, **{f"new_{f}": v for f, v in new.items()}})
        for f, v in new.items():
            set_committed_value(t, f, v)  # the loaded task shows the new dates, still unchanged

    table = Task.__table__
    if rows:
        db.execute(update(table).where(table.c.id == bindparam("row_id"))
                   .values({f: bindparam(f"new_{f}") for f in DATE_FIELDS}), rows)
    projects = Project.__table__
    now = datetime.now(UTC)
    db.execute(update(projects).where(projects.c.id == project.id)
               .values(projected_end_date=result.project_end, scheduled_at=now))
    set_committed_value(project, "projected_end_date", result.project_end)
    set_committed_value(project, "scheduled_at", now)
    _notify_moved(db, actor, project, moved)
    db.flush()


def _notify_moved(db: Session, actor: User, project: Project, moved: list[tuple[Task, date, date]]) -> None:
    """One notification per owner, so a slip that moves a dozen of someone's tasks doesn't
    bury their other notifications. It names their first task by number, with its old and new
    dates, and how many moved. The actor isn't told about their own change."""
    by_owner: dict[uuid.UUID, list[tuple[Task, date, date]]] = defaultdict(list)
    for item in moved:
        by_owner[item[0].owner_id].append(item)
    for owner, items in by_owner.items():
        task, old_start, old_end = min(items, key=lambda item: item[0].number)
        notify(db, workspace_id=project.workspace_id, recipients=[owner], type="task_moved", actor=actor,
               project_id=project.id, task_id=task.id, data={
                   "count": len(items),
                   "old_start": old_start.isoformat(), "new_start": task.scheduled_start.isoformat(),
                   "old_end": old_end.isoformat(), "new_end": task.scheduled_end.isoformat(),
               })


# ---------- previews and checks ----------

def _load(db: Session, project: Project) -> tuple[list[Task], list[tuple[uuid.UUID, uuid.UUID]], WorkCalendar]:
    """What `plan()` needs, read without locks: live tasks by number, links and the calendar."""
    tasks = list(db.scalars(select(Task).where(Task.project_id == project.id, Task.deleted_at.is_(None))
                            .order_by(Task.number)))
    links = [tuple(row) for row in db.execute(select(Dependency.predecessor_id, Dependency.successor_id)
                                              .where(Dependency.project_id == project.id))]
    return tasks, links, load_calendar(db, project.workspace_id)


@dataclass(frozen=True)
class TooEarly:
    earliest: date  # the first day the task can start
    waits_for: uuid.UUID | None  # the predecessor that ends last, or None: the project start decides


def check_not_before(db: Session, project: Project, task_id: uuid.UUID, day: date) -> TooEarly | None:
    """Whether a task can be told not to start before `day`. It can't if there is a working day
    on or after `day` that is before the earliest day its predecessors (or the project start)
    allow: the date would ask for an earlier start than the plan can give.

    The earliest day comes from `plan()` with the task's own date removed, so it's the same
    calculation as the save. A weekend just before that day is fine: it means the same day.
    """
    tasks, links, cal = _load(db, project)
    result = plan(project, tasks, links, cal, change=TaskChange(task_id, start_no_earlier_than=None))
    earliest = result.tasks[task_id].start
    if day >= earliest or not cal.calendar.working_days_from(day, 1)[0] < earliest:
        return None
    preds = [a for a, b in links if b == task_id and a in result.tasks]
    latest = max(preds, key=lambda p: result.tasks[p].end, default=None)
    return TooEarly(earliest, latest)


def late_by_days(end: date | None, target: date, cal: WorkCalendar) -> int | None:
    """Working days after the target, or None if it isn't late."""
    if end is None or end <= target:
        return None
    return working_days_between(target, end, cal.calendar) or None


def preview(
    db: Session, project: Project, *, change: TaskChange | None = None, start: date | None = None,
    target: date | None = None,
) -> PreviewOut:
    """What a change would do, without saving anything: `plan()` now, and with the change.

    Takes no locks, so the project can change before the save. The save runs `plan()` again.
    Check the caller's role and the change's rules first.
    """
    tasks, links, cal = _load(db, project)
    before = plan(project, tasks, links, cal)
    after = plan(project, tasks, links, cal, start=start, change=change)
    target = target or project.target_end_date

    moved = []
    for t in sorted(tasks, key=lambda t: (after.tasks[t.id].start, t.number)):
        old, new = before.tasks[t.id], after.tasks[t.id]
        if (old.start, old.end) != (new.start, new.end):
            moved.append(MovedTaskOut(
                id=t.id, key=f"{project.key}-{t.number}", title=t.title, old_start=old.start, old_end=old.end,
                new_start=new.start, new_end=new.end, was_critical=old.is_critical, is_critical=new.is_critical))
    return PreviewOut(
        project_end=before.project_end, new_project_end=after.project_end,
        target_end_date=project.target_end_date, new_target_end_date=target,
        late_by_days=late_by_days(before.project_end, project.target_end_date, cal),
        new_late_by_days=late_by_days(after.project_end, target, cal),
        moved=moved,
        critical_changed=any(before.tasks[t.id].is_critical != after.tasks[t.id].is_critical for t in tasks),
    )
