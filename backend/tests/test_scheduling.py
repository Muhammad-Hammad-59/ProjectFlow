"""Saved dates, slack and critical path: recalculated after every change that can move them.

The project starts on Tuesday 1 December 2026 unless a test changes it. Dates are inclusive.
"""
import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app.db.models import ActivityLog, Membership, User
from app.db.session import SessionLocal
from app.tasks import service as task_service
from app.tasks.schemas import TaskCreate
from app.workspaces import service as ws_service
from app.workspaces.schemas import HolidayIn
from tests.api_fixtures import (
    Person,
    add_person,
    create_project,
    create_task,
    get_project,
    list_tasks,
    make_project,
    make_task,
    overlap,
    project_logs,
    project_url,
    project_version,
    schedule_logs,
    task_logs,
    task_row,
    tasks_url,
)


@pytest.fixture
def project(client, team):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["manager"], "manager")
    return project_id


def link(client, ws_id, project_id, by: Person, before, after):
    """`after` waits for `before`."""
    r = client.post(f"{tasks_url(ws_id, project_id, after)}/links", json={"predecessor_id": before},
                    headers=by.headers)
    assert r.status_code == 201, r.text


def set_start(client, ws_id, project_id, by: Person, start):
    version = get_project(client, ws_id, project_id, by)["version"]
    r = client.patch(project_url(ws_id, project_id), json={"version": version, "start_date": start},
                     headers=by.headers)
    assert r.status_code == 200, r.text
    return r.json()


def plan(client, ws_id, project_id, by: Person):
    """{title: (start, end, slack, critical)}"""
    return {t["title"]: (t["scheduled_start"], t["scheduled_end"], t["slack_days"], t["is_critical"])
            for t in list_tasks(client, ws_id, project_id, by)}


def holidays_url(ws_id):
    return f"/api/workspaces/{ws_id}/holidays"


# ---------- the calculation ----------

def test_worked_example_from_how_it_works(client, team, project):
    """docs/how-it-works.md, section 5: 10 working days, Design → Build → Test critical, Docs 3 days of slack."""
    ws_id, p = team
    admin = p["admin"]
    ids = {title: make_task(client, ws_id, project, admin, title=title, estimate=days)["id"]
           for title, days in (("Design", 3), ("Build", 5), ("Docs", 2), ("Test", 2))}
    for before, after in (("Design", "Build"), ("Design", "Docs"), ("Build", "Test"), ("Docs", "Test")):
        link(client, ws_id, project, admin, ids[before], ids[after])

    saved = set_start(client, ws_id, project, p["manager"], "2026-11-02")  # a Monday
    assert saved["projected_end_date"] == "2026-11-13"  # the second Friday
    assert plan(client, ws_id, project, admin) == {
        "Design": ("2026-11-02", "2026-11-04", 0, True),
        "Build": ("2026-11-05", "2026-11-11", 0, True),
        "Docs": ("2026-11-05", "2026-11-06", 3, False),
        "Test": ("2026-11-12", "2026-11-13", 0, True),
    }
    tasks = {t["title"]: t for t in list_tasks(client, ws_id, project, admin)}
    assert tasks["Test"]["waits_for"] == [ids["Build"], ids["Docs"]]  # in task number order

    # New dates don't change versions, so open forms stay valid. The project's one edit does.
    assert {t["version"] for t in tasks.values()} == {1}
    assert project_version(project) == 2
    # One rescheduled row per moved task, all part of the start date change.
    [edit] = [log for log in project_logs(project) if (log.entity_type, log.action) == ("project", "updated")]
    moved = [log for log in schedule_logs(project) if log.request_id == edit.request_id]
    assert edit.request_id is not None
    assert {str(log.task_id) for log in moved} == set(ids.values())
    design = next(log for log in moved if str(log.task_id) == ids["Design"])
    assert design.changes == {"scheduled_start": {"old": "2026-12-01", "new": "2026-11-02"},
                              "scheduled_end": {"old": "2026-12-03", "new": "2026-11-04"}}
    assert str(design.actor_id) == p["manager"].id


@pytest.mark.parametrize(("estimate", "unit", "end"), [
    (0, "days", "2026-12-01"),  # no estimate still takes a day
    (1, "days", "2026-12-01"),
    (2.5, "days", "2026-12-03"),  # rounded up
    (0.5, "hours", "2026-12-01"),
    (8, "hours", "2026-12-01"),  # the workspace's 8 hours per day
    (9, "hours", "2026-12-02"),
])
def test_durations(client, team, project, estimate, unit, end):
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"], estimate=estimate, estimate_unit=unit)
    assert (task["scheduled_start"], task["scheduled_end"]) == ("2026-12-01", end)


def test_parents_summarise_their_subtasks(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    parent = make_task(client, ws_id, project, admin, title="Parent", estimate=9)["id"]
    make_task(client, ws_id, project, admin, title="Short", parent_id=parent, estimate=2)
    make_task(client, ws_id, project, admin, title="Long", parent_id=parent, estimate=4)
    make_task(client, ws_id, project, admin, title="Other", estimate=1)
    assert plan(client, ws_id, project, admin) == {
        "Parent": ("2026-12-01", "2026-12-04", 0, True),  # its own estimate no longer counts
        "Short": ("2026-12-01", "2026-12-02", 2, False),
        "Long": ("2026-12-01", "2026-12-04", 0, True),
        "Other": ("2026-12-01", "2026-12-01", 3, False),
    }


def test_estimate_change_moves_the_plan_and_logs_it_as_one_change(client, team, project):
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"], estimate=1)
    r = client.patch(tasks_url(ws_id, project, task["id"]), json={"version": 1, "estimate": 3},
                     headers=p["manager"].headers)
    assert r.status_code == 200
    assert (r.json()["scheduled_end"], r.json()["version"]) == ("2026-12-03", 2)
    assert get_project(client, ws_id, project, p["admin"])["projected_end_date"] == "2026-12-03"
    edit, moved = task_logs(project)[-1], schedule_logs(project)[-1]
    assert moved.request_id == edit.request_id is not None
    assert moved.changes["scheduled_end"] == {"old": "2026-12-01", "new": "2026-12-03"}


def test_projected_end_is_null_while_nothing_takes_time(client, team, project):
    ws_id, p = team
    admin = p["admin"]

    def projected_end():
        return get_project(client, ws_id, project, admin)["projected_end_date"]

    assert projected_end() is None
    make_task(client, ws_id, project, admin, title="Launch", kind="milestone")
    assert projected_end() is None
    task = make_task(client, ws_id, project, admin, estimate=2)
    assert projected_end() == "2026-12-02"
    assert client.delete(tasks_url(ws_id, project, task["id"]), headers=admin.headers).status_code == 204
    assert projected_end() is None


# ---------- milestones ----------

def test_milestones_sit_on_their_latest_predecessor(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    long = make_task(client, ws_id, project, admin, title="Long", estimate=3)["id"]
    short = make_task(client, ws_id, project, admin, title="Short", estimate=1)["id"]
    launch = make_task(client, ws_id, project, admin, title="Launch", kind="milestone", estimate=5)
    make_task(client, ws_id, project, admin, title="Kickoff", kind="milestone")
    assert (launch["kind"], launch["estimate"]) == ("milestone", 0)  # milestones take no time
    assert task_logs(project)[2].changes["estimate"] == 0
    for before in (long, short):
        link(client, ws_id, project, admin, before, launch["id"])

    set_start(client, ws_id, project, admin, "2026-12-02")
    assert plan(client, ws_id, project, admin) == {
        "Long": ("2026-12-02", "2026-12-04", 0, True),
        "Short": ("2026-12-02", "2026-12-02", 2, False),
        "Launch": ("2026-12-04", "2026-12-04", 0, True),
        "Kickoff": ("2026-12-02", "2026-12-02", 2, False),  # no predecessors: the first working day
    }


def test_milestone_rules(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    parent = make_task(client, ws_id, project, admin, title="Parent")["id"]
    sub = make_task(client, ws_id, project, admin, parent_id=parent)["id"]
    milestone = make_task(client, ws_id, project, admin, kind="milestone")["id"]

    def refused(r, message):
        return (r.status_code, r.json()["detail"]) == (409, message)

    assert refused(create_task(client, ws_id, project, admin, parent_id=parent, kind="milestone"),
                   "A subtask can't be a milestone.")
    assert refused(create_task(client, ws_id, project, admin, parent_id=milestone),
                   "A milestone can't have subtasks.")
    for task_id, message in ((parent, "A milestone can't have subtasks."), (sub, "A subtask can't be a milestone.")):
        r = client.patch(tasks_url(ws_id, project, task_id), json={"version": 1, "kind": "milestone"},
                         headers=admin.headers)
        assert refused(r, message)

    task = make_task(client, ws_id, project, admin, title="Becomes one", estimate=4)
    r = client.patch(tasks_url(ws_id, project, task["id"]), json={"version": 1, "kind": "milestone"},
                     headers=admin.headers)
    assert (r.json()["estimate"], r.json()["scheduled_end"]) == (0, "2026-12-01")
    assert task_logs(project)[-1].changes == {"kind": {"old": "task", "new": "milestone"},
                                              "estimate": {"old": 4, "new": 0}}


# ---------- project and calendar changes ----------

@pytest.mark.parametrize("dates", [{"start_date": "1999-12-31"}, {"target_end_date": "2101-01-01"}])
def test_project_dates_stay_between_2000_and_2100(client, team, dates):
    """So the engine's calendar can't run past the last date Python can show."""
    ws_id, p = team
    assert create_project(client, ws_id, p["admin"], **dates).status_code == 422


def test_calendar_changes_recalculate_active_projects_and_restore_catches_up(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    task = make_task(client, ws_id, project, admin, estimate=4)["id"]  # Tue 1 to Fri 4 Dec
    old = make_project(client, ws_id, admin, key="OLD", name="Old")["id"]
    old_task = make_task(client, ws_id, old, admin, estimate=4)["id"]
    assert client.post(f"{project_url(ws_id, old)}/archive", headers=admin.headers).status_code == 200

    def ends():
        return task_row(task).scheduled_end, task_row(old_task).scheduled_end

    r = client.post(holidays_url(ws_id), json={"date": "2026-12-02", "name": "Day off"}, headers=admin.headers)
    assert r.status_code == 201
    holiday = r.json()["id"]
    assert ends() == (date(2026, 12, 7), date(2026, 12, 4))  # the archived project is skipped
    with SessionLocal() as db:  # the holiday's row and the moved task's row are one change
        holiday_log = db.scalar(select(ActivityLog).where(ActivityLog.entity_id == uuid.UUID(holiday)))
    assert schedule_logs(project)[-1].request_id == holiday_log.request_id is not None
    assert client.post(f"{project_url(ws_id, old)}/restore", headers=admin.headers).status_code == 200
    assert ends() == (date(2026, 12, 7), date(2026, 12, 7))

    r = client.patch(f"/api/workspaces/{ws_id}", json={"working_days": [1, 2, 3, 4]}, headers=admin.headers)
    assert r.status_code == 200
    assert ends() == (date(2026, 12, 8), date(2026, 12, 8))  # Tue 1, Thu 3, Mon 7, Tue 8
    assert client.delete(f"{holidays_url(ws_id)}/{holiday}", headers=admin.headers).status_code == 204
    assert ends() == (date(2026, 12, 7), date(2026, 12, 7))


# ---------- changes at the same moment ----------

@pytest.mark.parametrize("first", ["task", "holiday"])
def test_a_holiday_and_a_new_task_at_the_same_moment(client, team, project, first):
    """Whichever waits, the saved plan includes both, and they don't deadlock."""
    ws_id, p = team
    admin = p["admin"]
    holiday = HolidayIn(date=date(2026, 12, 1), name="Day off")

    def in_db(db):
        actor = db.get(User, uuid.UUID(admin.id))
        if first == "task":
            caller = db.get(Membership, (uuid.UUID(ws_id), actor.id))
            task_service.create_task(db, actor, caller, uuid.UUID(project), TaskCreate(title="New"))
        else:
            ws_service.add_holiday(db, actor, uuid.UUID(ws_id), holiday)

    def request():
        if first == "task":
            return client.post(holidays_url(ws_id), json={"date": "2026-12-01", "name": "Day off"},
                               headers=admin.headers)
        return create_task(client, ws_id, project, admin, title="New")

    r = overlap(in_db, request)
    assert r.status_code == 201, r.text
    [task] = list_tasks(client, ws_id, project, admin)
    assert task["scheduled_start"] == "2026-12-02"  # the holiday moved it
