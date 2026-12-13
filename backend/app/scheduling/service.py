"""Working out a project's dates, slack and critical path: the only code that calls the engine.

`plan()` is the one calculation. `recalculate()` saves its result, and `preview()` runs it on a
proposed change without saving anything, so what people see before saving is what gets saved.

Saved dates never change a task's or project's `version`. They're written with Core updates,
so a recalculation can't make someone's open form out of date.

Lock order: projects (in id order), memberships, then `lock_schedule()` for tasks, then other
changes. Tasks, projects and workspaces all use this file, so it imports none of them.
"""
import math
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import bindparam, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.db.activity import json_safe, log_activity
from app.db.models import Dependency, Holiday, Project, Task, User, Workspace
from app.scheduling.schemas import MovedTaskOut, PreviewOut
from engine import (
    Calendar,
    CycleError,
    Link,
    TaskSchedule,
    schedule,
    summarize,
    working_days_between,
)
from engine import Task as EngineTask  # the name clashes with the Task model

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


def duration(task: "Task | PlanTask", hours_per_day: Decimal) -> int:
    """Whole working days. Milestones take 0. Anything shorter than a day, even no estimate,
    takes 1, so every task shows up on the plan."""
    if task.kind == "milestone":
        return 0
    days = task.estimate if task.estimate_unit == "days" else task.estimate / hours_per_day
    return max(1, math.ceil(days))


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

    @classmethod
    def of(cls, t: Task) -> "PlanTask":
        return cls(t.id, t.parent_id, t.number, t.title, t.kind, t.estimate, t.estimate_unit)


@dataclass(frozen=True)
class TaskChange:
    """A proposed change to one task's estimate, unit or kind. None means no change. Check it
    with the same rules as the save first (`check_schedule_change()` in app/tasks/service.py)."""

    task_id: uuid.UUID
    estimate: Decimal | None = None
    estimate_unit: str | None = None
    kind: str | None = None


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
        result = schedule([EngineTask(id=i, duration=d) for i, d in durations.items()], edges,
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
    """
    tasks = list(db.scalars(select(Task).where(Task.project_id == project.id, Task.deleted_at.is_(None))
                            .order_by(Task.id)))
    links = db.execute(select(Dependency.predecessor_id, Dependency.successor_id)
                       .where(Dependency.project_id == project.id)).all()
    result = plan(project, tasks, links, cal or load_calendar(db, project.workspace_id))

    rows = []
    for t in tasks:
        s = result.tasks[t.id]
        new = dict(zip(DATE_FIELDS, (s.start, s.end, s.slack, s.is_critical), strict=True))
        if all(getattr(t, f) == v for f, v in new.items()):
            continue
        if (t.scheduled_start, t.scheduled_end) != (s.start, s.end):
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
    db.flush()


# ---------- previews ----------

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
    tasks = list(db.scalars(select(Task).where(Task.project_id == project.id, Task.deleted_at.is_(None))
                            .order_by(Task.number)))
    links = [tuple(row) for row in db.execute(select(Dependency.predecessor_id, Dependency.successor_id)
                                              .where(Dependency.project_id == project.id))]
    cal = load_calendar(db, project.workspace_id)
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
