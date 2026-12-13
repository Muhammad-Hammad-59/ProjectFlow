"""Helpers on top of a schedule: a parent's summary, and gaps between dates."""
from collections.abc import Iterable
from datetime import date, timedelta

from engine.calendar import Calendar
from engine.models import TaskSchedule


def summarize(schedules: Iterable[TaskSchedule]) -> TaskSchedule:
    """A parent's dates from its subtasks: earliest start, latest end, smallest slack,
    and critical if any subtask is. Parents are never scheduled themselves.
    """
    items = list(schedules)
    if not items:
        raise ValueError("A summary needs at least one subtask schedule.")
    return TaskSchedule(
        start=min(s.start for s in items),
        end=max(s.end for s in items),
        slack=min(s.slack for s in items),
        is_critical=any(s.is_critical for s in items),
    )


def working_days_between(start: date, end: date, calendar: Calendar) -> int:
    """Working days after `start`, up to and including `end`; 0 if `end` isn't later.

    Used for "ends N working days after the target": a project ending on the next
    working day after its target is 1 day late, and weekends or holidays in between
    don't count.
    """
    count = 0
    day = start + timedelta(days=1)
    while day <= end:
        if calendar.is_working_day(day):
            count += 1
        day += timedelta(days=1)
    return count
