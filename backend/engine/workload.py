"""Workload: a task's hours shared out over the working days it is scheduled on.

The dates come from the schedule; this only divides hours between them, with the same
calendar, so the Workload view and the Timeline always agree on which days count.
"""
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal

from engine.calendar import Calendar

# Shares are cut to this precision, and the last day takes what's left, so the shares
# always add up to exactly the task's hours (20 h over 3 days: 6.6666, 6.6666, 6.6668).
_STEP = Decimal("0.0001")


def spread_hours(start: date, end: date, hours: Decimal, calendar: Calendar) -> dict[date, Decimal]:
    """Each working day from `start` to `end` (both included) with an even share of `hours`.

    Zero hours still lists the days (each with 0), so a task with no estimate shows up on
    the days it runs. No working days in the range gives `{}`.
    """
    if end < start:
        raise ValueError("The end can't be before the start.")
    if hours < 0:
        raise ValueError("Hours can't be negative.")
    days: list[date] = []
    day = start
    while day <= end:
        if calendar.is_working_day(day):
            days.append(day)
        day += timedelta(days=1)
    if not days:
        return {}
    share = (hours / len(days)).quantize(_STEP, rounding=ROUND_DOWN)
    shares = {day: share for day in days}
    shares[days[-1]] = hours - share * (len(days) - 1)
    return shares
