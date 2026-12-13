"""Tests for engine/summary.py: parents' summaries and the late gap in working days."""
from datetime import date

import pytest

from engine import Calendar, TaskSchedule, summarize, working_days_between

MON_TO_FRI = Calendar(working_weekdays={0, 1, 2, 3, 4})


def sched(start: date, end: date, slack: int) -> TaskSchedule:
    return TaskSchedule(start=start, end=end, slack=slack, is_critical=slack == 0)


# --- summarize ----------------------------------------------------------------


def test_parent_spans_its_subtasks_with_the_smallest_slack():
    early = sched(date(2026, 11, 2), date(2026, 11, 4), 3)
    critical = sched(date(2026, 11, 5), date(2026, 11, 11), 0)
    late_free = sched(date(2026, 11, 3), date(2026, 11, 13), 2)
    summary = summarize([early, critical, late_free])
    assert summary == TaskSchedule(
        start=date(2026, 11, 2), end=date(2026, 11, 13), slack=0, is_critical=True
    )


def test_parent_is_not_critical_when_no_subtask_is():
    summary = summarize([sched(date(2026, 11, 2), date(2026, 11, 2), 4),
                         sched(date(2026, 11, 3), date(2026, 11, 3), 1)])
    assert (summary.slack, summary.is_critical) == (1, False)


def test_summary_needs_a_subtask():
    with pytest.raises(ValueError):
        summarize([])


# --- working_days_between -----------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 12, 14), date(2026, 12, 14), 0),  # same day: not late
        (date(2026, 12, 14), date(2026, 12, 11), 0),  # end before start
        (date(2026, 12, 14), date(2026, 12, 18), 4),  # Mon -> Fri
        (date(2026, 12, 11), date(2026, 12, 14), 1),  # Fri -> Mon skips the weekend
        (date(2026, 12, 12), date(2026, 12, 14), 1),  # target on a Saturday
        (date(2026, 12, 11), date(2026, 12, 13), 0),  # ends on a Sunday: no working day after
    ],
)
def test_working_days_between_skips_weekends(start, end, expected):
    assert working_days_between(start, end, MON_TO_FRI) == expected


def test_working_days_between_skips_holidays():
    christmas = Calendar(working_weekdays={0, 1, 2, 3, 4}, holidays={date(2026, 12, 25)})
    # Thu 24 -> Mon 28: Fri 25 is a holiday, so only Monday counts.
    assert working_days_between(date(2026, 12, 24), date(2026, 12, 28), christmas) == 1
