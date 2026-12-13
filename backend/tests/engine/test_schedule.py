"""Tests for the scheduling engine (backend/engine).

Project start is Monday 2026-11-02 in every test. Dates are inclusive:
a 3-day task that starts on Monday ends on Wednesday.
"""
from datetime import date

import pytest

from engine import Calendar, CycleError, Link, Task, schedule

MON = date(2026, 11, 2)
MON_TO_FRI = {0, 1, 2, 3, 4}


def cal(*holidays: date) -> Calendar:
    return Calendar(working_weekdays=MON_TO_FRI, holidays=set(holidays))


def link(predecessor: str, successor: str) -> Link:
    """`successor` waits for `predecessor`."""
    return Link(predecessor=predecessor, successor=successor)


# --- Worked example from docs/how-it-works.md --------------------------------


@pytest.fixture
def worked_example():
    tasks = [
        Task(id="design", duration=3),
        Task(id="build", duration=5),
        Task(id="docs", duration=2),
        Task(id="test", duration=2),
    ]
    links = [
        link("design", "build"),
        link("design", "docs"),
        link("build", "test"),
        link("docs", "test"),
    ]
    return schedule(tasks, links, project_start=MON, calendar=cal())


def test_worked_example_dates(worked_example):
    t = worked_example.tasks
    assert (t["design"].start, t["design"].end) == (date(2026, 11, 2), date(2026, 11, 4))
    assert (t["build"].start, t["build"].end) == (date(2026, 11, 5), date(2026, 11, 11))
    assert (t["docs"].start, t["docs"].end) == (date(2026, 11, 5), date(2026, 11, 6))
    assert (t["test"].start, t["test"].end) == (date(2026, 11, 12), date(2026, 11, 13))


def test_worked_example_takes_ten_working_days(worked_example):
    # 10 working days from Mon 2026-11-02 ends on the second Friday.
    assert worked_example.project_end == date(2026, 11, 13)


def test_worked_example_critical_path(worked_example):
    t = worked_example.tasks
    for task_id in ("design", "build", "test"):
        assert t[task_id].is_critical, task_id
        assert t[task_id].slack == 0, task_id


def test_worked_example_docs_has_three_days_slack(worked_example):
    docs = worked_example.tasks["docs"]
    assert docs.slack == 3
    assert not docs.is_critical


# --- Counting working days ----------------------------------------------------


def test_three_day_task_starting_monday_ends_wednesday():
    result = schedule([Task(id="a", duration=3)], [], project_start=MON, calendar=cal())
    assert result.tasks["a"].start == MON
    assert result.tasks["a"].end == date(2026, 11, 4)


def test_task_skips_weekend():
    # a: Mon-Wed. b starts Thu and runs Thu, Fri, Mon.
    tasks = [Task(id="a", duration=3), Task(id="b", duration=3)]
    result = schedule(tasks, [link("a", "b")], project_start=MON, calendar=cal())
    assert result.tasks["b"].start == date(2026, 11, 5)
    assert result.tasks["b"].end == date(2026, 11, 9)


def test_holiday_in_the_middle_of_a_task():
    # Tue 2026-11-03 is a holiday: the 3 days are Mon, Wed, Thu.
    result = schedule(
        [Task(id="a", duration=3)], [], project_start=MON, calendar=cal(date(2026, 11, 3))
    )
    assert result.tasks["a"].start == MON
    assert result.tasks["a"].end == date(2026, 11, 5)


def test_successor_starts_on_next_working_day_after_holiday():
    # a: Mon-Tue. Wed is a holiday, so b starts Thu.
    tasks = [Task(id="a", duration=2), Task(id="b", duration=1)]
    result = schedule(
        tasks, [link("a", "b")], project_start=MON, calendar=cal(date(2026, 11, 4))
    )
    assert result.tasks["a"].end == date(2026, 11, 3)
    assert result.tasks["b"].start == date(2026, 11, 5)
    assert result.tasks["b"].end == date(2026, 11, 5)


# --- Task with no links -------------------------------------------------------


def test_task_with_no_links_starts_on_project_start_and_has_slack_to_project_end():
    tasks = [
        Task(id="design", duration=3),
        Task(id="build", duration=5),
        Task(id="test", duration=2),
        Task(id="logo", duration=2),
    ]
    links = [link("design", "build"), link("build", "test")]
    result = schedule(tasks, links, project_start=MON, calendar=cal())

    logo = result.tasks["logo"]
    assert logo.start == MON
    assert logo.end == date(2026, 11, 3)
    # Project ends on working day 10; logo ends on day 2.
    assert result.project_end == date(2026, 11, 13)
    assert logo.slack == 8
    assert not logo.is_critical


# --- Empty and milestone-only projects ------------------------------------------
# The engine still returns a project_end here (the first working day); the service
# saves null instead, because nothing takes any time.

SAT = date(2026, 10, 31)


def test_empty_project_has_no_tasks():
    result = schedule([], [], project_start=SAT, calendar=cal())
    assert result.tasks == {}
    assert result.project_end == MON


def test_milestones_only_sit_on_the_first_working_day():
    tasks = [Task(id="kickoff", duration=0), Task(id="launch", duration=0)]
    result = schedule(tasks, [link("kickoff", "launch")], project_start=SAT, calendar=cal())
    for task_id in ("kickoff", "launch"):
        assert (result.tasks[task_id].start, result.tasks[task_id].end) == (MON, MON)
    assert result.project_end == MON


def test_milestone_without_predecessors_counts_slack_from_the_day_it_shows():
    # Shown on Monday; the project ends Wednesday, so it can move 2 days, not 3.
    tasks = [Task(id="kickoff", duration=0), Task(id="work", duration=3), Task(id="start", duration=0)]
    result = schedule(tasks, [link("start", "work")], project_start=MON, calendar=cal())
    assert (result.tasks["kickoff"].start, result.tasks["kickoff"].slack) == (MON, 2)
    # One that something waits for at the start is critical.
    assert (result.tasks["start"].slack, result.tasks["start"].is_critical) == (0, True)


# --- "Don't start before" dates ------------------------------------------------
# The worked example again, with one task held back (Plan D: dragging a timeline bar).


def worked_example_with(**not_before: date):
    durations = {"design": 3, "build": 5, "docs": 2, "test": 2}
    tasks = [Task(id=t, duration=d, not_before=not_before.get(t)) for t, d in durations.items()]
    links = [link("design", "build"), link("design", "docs"), link("build", "test"), link("docs", "test")]
    return schedule(tasks, links, project_start=MON, calendar=cal())


def test_not_before_later_than_predecessors_holds_the_task_back():
    t = worked_example_with(docs=date(2026, 11, 9)).tasks
    assert (t["docs"].start, t["docs"].end) == (date(2026, 11, 9), date(2026, 11, 10))
    assert t["docs"].slack == 1  # 3 days of slack, 2 used by the date
    assert t["test"].start == date(2026, 11, 12)  # nothing else moves


def test_not_before_earlier_than_predecessors_changes_nothing():
    t = worked_example_with(docs=date(2026, 11, 3)).tasks
    assert t["docs"].start == date(2026, 11, 5)  # still right after Design


def test_not_before_past_the_slack_moves_the_end_and_the_critical_path():
    result = worked_example_with(docs=date(2026, 11, 11))
    t = result.tasks
    assert (t["docs"].start, t["docs"].end) == (date(2026, 11, 11), date(2026, 11, 12))
    assert (t["test"].start, t["test"].end) == (date(2026, 11, 13), date(2026, 11, 16))
    assert result.project_end == date(2026, 11, 16)
    # The date now drives the end, so the path is Docs → Test. Design and Build can slip 1 day.
    assert t["docs"].is_critical and t["test"].is_critical
    assert (t["design"].slack, t["build"].slack) == (1, 1)
    assert not t["design"].is_critical and not t["build"].is_critical


@pytest.mark.parametrize(
    "not_before, holidays, expected",
    [
        (date(2026, 11, 7), (), date(2026, 11, 9)),  # Saturday: the next Monday
        (date(2026, 11, 9), (date(2026, 11, 9),), date(2026, 11, 10)),  # a holiday: the next day
        (date(2026, 10, 26), (), MON),  # before the project start: no effect
    ],
    ids=["weekend", "holiday", "before-start"],
)
def test_not_before_uses_the_first_working_day_on_or_after_it(not_before, holidays, expected):
    result = schedule([Task(id="a", duration=1, not_before=not_before)], [], MON, cal(*holidays))
    assert result.tasks["a"].start == expected


def test_milestone_not_before_sits_on_that_day_and_its_successor_starts_after():
    tasks = [
        Task(id="launch", duration=0, not_before=date(2026, 11, 4)),
        Task(id="party", duration=1),
        Task(id="weekend", duration=0, not_before=date(2026, 11, 7)),
    ]
    t = schedule(tasks, [link("launch", "party")], MON, cal()).tasks
    assert (t["launch"].start, t["launch"].end) == (date(2026, 11, 4), date(2026, 11, 4))
    assert t["party"].start == date(2026, 11, 5)
    assert t["weekend"].start == date(2026, 11, 9)  # a Saturday moves to Monday


def test_milestone_not_before_later_than_its_predecessor():
    tasks = [Task(id="test", duration=2), Task(id="launch", duration=0, not_before=date(2026, 11, 6))]
    result = schedule(tasks, [link("test", "launch")], MON, cal())
    assert result.tasks["launch"].start == date(2026, 11, 6)
    assert result.project_end == date(2026, 11, 6)
    assert result.tasks["test"].slack == 3


# --- Loops --------------------------------------------------------------------


@pytest.mark.parametrize(
    "loop",
    [
        ["a"],  # task waits for itself
        ["a", "b"],
        ["a", "b", "c"],
        ["a", "b", "c", "d", "e"],
    ],
    ids=["self", "two", "three", "five"],
)
def test_loop_raises_error_naming_the_loop(loop):
    # "start" feeds into the loop but is not part of it.
    tasks = [Task(id="start", duration=1)] + [Task(id=t, duration=1) for t in loop]
    links = [link("start", loop[0])]
    links += [link(loop[i], loop[(i + 1) % len(loop)]) for i in range(len(loop))]

    with pytest.raises(CycleError) as exc_info:
        schedule(tasks, links, project_start=MON, calendar=cal())

    err = exc_info.value
    assert err.cycle[0] == err.cycle[-1], "cycle should be closed, e.g. a -> b -> a"
    assert len(err.cycle) == len(loop) + 1
    assert set(err.cycle) == set(loop)
    message = str(err)
    for task_id in loop:
        assert task_id in message
    assert "start" not in message
