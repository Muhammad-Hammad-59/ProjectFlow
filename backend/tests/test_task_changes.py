"""Editing and moving tasks: versions, the Done rule, card order, owners, and requests at the same moment."""
import uuid
from datetime import UTC, datetime

import pytest

from app.db.models import Membership, User
from app.tasks import service
from app.tasks.schemas import TaskCreate, TaskUpdate
from tests.api_fixtures import (
    Person,
    add_person,
    create_task,
    hold_project,
    list_tasks,
    make_project,
    make_task,
    overlap,
    race,
    saved_project,
    saved_task,
    set_archived,
    set_task,
    task_logs,
    task_row,
    tasks_url,
)

STALE = "Someone else changed this task. Reload and try again."
OPEN_SUBTASKS = "This task still has open subtasks. Close them first, or close them all together."
BOARD_CHANGED = "The board changed. Reload and try again."
# Two ways to change a status. Both must follow the same rules.
EITHER_WAY = pytest.mark.parametrize("how", ["edit", "move"])


@pytest.fixture
def project(client, team):
    """The team's manager is a member of it, and the viewer is a viewer. The member isn't in it."""
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["manager"], "member")
    add_person(ws_id, project_id, p["viewer"], "viewer")
    return project_id


def edit(client, ws_id, project_id, by: Person, task_id, version=1, **body):
    return client.patch(tasks_url(ws_id, project_id, task_id), json={"version": version, **body},
                        headers=by.headers)


def move(client, ws_id, project_id, by: Person, task_id, status, version=1, **body):
    return client.post(f"{tasks_url(ws_id, project_id, task_id)}/move",
                       json={"version": version, "status": status, **body}, headers=by.headers)


def set_status(how, client, ws_id, project_id, by: Person, task_id, status, version=1, **body):
    if how == "edit":
        return edit(client, ws_id, project_id, by, task_id, version, status=status, **body)
    return move(client, ws_id, project_id, by, task_id, status, version, **body)


def column(client, ws_id, project_id, by: Person, status):
    return [t["title"] for t in list_tasks(client, ws_id, project_id, by) if t["status"] == status]


def state(project_id, *task_ids):
    """Everything a refused request must not change."""
    rows = []
    for task_id in task_ids:
        t = task_row(task_id)
        rows.append((t.title, t.status, t.owner_id, t.estimate, t.position, t.version, t.completed_at))
    return saved_project(project_id), rows


# ---------- edit ----------

def test_edit_saves_and_logs_only_changes_and_increases_the_version_once(client, team, project):
    """Even when the status and other fields change together."""
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"], title="Old", description="Text", estimate=2)
    r = edit(client, ws_id, project, p["manager"], task["id"], title=" New ", description="", status="in_progress",
             estimate=1.5, estimate_unit="hours", priority="medium", owner_id=p["manager"].id)
    assert r.status_code == 200
    changed = {"title": "New", "description": None, "status": "in_progress", "estimate": 1.5,
               "estimate_unit": "hours", "version": 2,
               "scheduled_end": "2026-12-01",  # 2 days became 1.5 hours, so it now takes 1 day
               "owner": {"user_id": p["manager"].id, "full_name": "Manager Person"}}
    assert r.json() == task | changed
    assert list_tasks(client, ws_id, project, p["viewer"]) == [r.json()]  # it was committed
    log = task_logs(project)[-1]
    assert (log.action, str(log.task_id), str(log.actor_id)) == ("updated", task["id"], p["manager"].id)
    assert log.request_id is not None  # a new estimate recalculates, and those rows share it
    assert log.changes == {
        "title": {"old": "Old", "new": "New"}, "description": {"old": "Text", "new": None},
        "status": {"old": "todo", "new": "in_progress"}, "estimate": {"old": 2, "new": 1.5},
        "estimate_unit": {"old": "days", "new": "hours"}, "owner_id": {"old": None, "new": p["manager"].id},
    }


@pytest.mark.parametrize("body", [
    {}, {"title": " Task ", "status": "todo", "estimate": "0.00", "close_subtasks": True},
    {"title": None, "description": None, "status": None, "priority": None, "estimate": None, "estimate_unit": None},
], ids=["version only", "same values", "nulls"])
def test_edit_without_changes_saves_and_logs_nothing(client, team, project, body):
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"], owner_id=p["admin"].id)
    before = state(project, task["id"])
    r = edit(client, ws_id, project, p["admin"], task["id"], **body)
    assert r.status_code == 200 and r.json() == task
    assert state(project, task["id"]) == before


def test_invalid_input(client, team, project):
    ws_id, p = team
    task_id = make_task(client, ws_id, project, p["admin"])["id"]
    before = state(project, task_id)
    url, headers = tasks_url(ws_id, project, task_id), p["admin"].headers
    for body in ({"title": "No version"}, {"version": 0}, {"version": 1, "title": " "},
                 {"version": 1, "estimate": -1}, {"version": 1, "parent_id": None}, {"version": 1, "position": "1"}):
        assert client.patch(url, json=body, headers=headers).status_code == 422, body
    for body in ({"status": "done"}, {"version": 1}, {"version": 1, "status": "blocked"},
                 {"version": 1, "status": "todo", "after_id": "nope"}, {"version": 1, "status": "todo", "title": "x"}):
        assert client.post(f"{url}/move", json=body, headers=headers).status_code == 422, body
    assert state(project, task_id) == before


# ---------- versions ----------

def test_old_version_is_refused_before_other_rules(client, team, project):
    """Even without changes, or when another rule would also refuse it."""
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"])["id"]
    make_task(client, ws_id, project, p["admin"], parent_id=task)
    assert edit(client, ws_id, project, p["admin"], task, title="First").json()["version"] == 2
    before = state(project, task)
    for r in (edit(client, ws_id, project, p["manager"], task, title="Second"),
              edit(client, ws_id, project, p["manager"], task),
              edit(client, ws_id, project, p["manager"], task, owner_id=p["viewer"].id, status="done", estimate=5),
              move(client, ws_id, project, p["manager"], task, "done", after_id=str(uuid.uuid4())),
              move(client, ws_id, project, p["manager"], task, "todo")):
        assert r.status_code == 409 and r.json()["detail"] == STALE
    assert state(project, task) == before


@EITHER_WAY
def test_two_changes_from_the_same_version(client, team, project, how):
    """The second one waits, then is refused. It never overwrites the first."""
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"])["id"]

    def first(db):
        change_in(db, ws_id, project, p["admin"], lambda *args: service.update_task(
            *args, uuid.UUID(task), TaskUpdate(version=1, title="First")))

    r = overlap(first, lambda: set_status(how, client, ws_id, project, p["manager"], task, "done"))
    assert r.status_code == 409 and r.json()["detail"] == STALE
    saved = task_row(task)
    assert (saved.title, saved.status, saved.version) == ("First", "todo", 2)


def change_in(db, ws_id, project_id, by: Person, run):
    """Call a service function as the API does, but don't commit."""
    actor = db.get(User, uuid.UUID(by.id))
    return run(db, actor, db.get(Membership, (uuid.UUID(ws_id), actor.id)), uuid.UUID(project_id))


# ---------- estimates and owners ----------

def test_parent_estimate_cannot_change_while_it_has_subtasks(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    parent = make_task(client, ws_id, project, admin, estimate=3)["id"]
    sub = make_task(client, ws_id, project, admin, parent_id=parent)["id"]
    before = state(project, parent)
    for body in ({"estimate": 4}, {"estimate_unit": "hours"}):
        r = edit(client, ws_id, project, admin, parent, title="Not saved", **body)
        assert r.status_code == 409 and r.json()["detail"] == "Set estimates on the subtasks instead."
    assert state(project, parent) == before
    # The same estimate is fine, and so is any estimate on the subtask.
    assert edit(client, ws_id, project, admin, parent, title="Saved", estimate=3).status_code == 200
    assert edit(client, ws_id, project, admin, sub, estimate=4).status_code == 200
    set_task(sub, deleted_at=datetime.now(UTC))
    assert edit(client, ws_id, project, admin, parent, version=2, estimate=4).status_code == 200


def test_owner_changes(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    task = make_task(client, ws_id, project, admin, owner_id=p["manager"].id)["id"]
    before = state(project, task)
    for owner_id, code, detail in (
        (uuid.uuid4(), 404, "Member not found"), (p["viewer"].id, 409, "Viewers can't own tasks."),
        (p["member"].id, 409, "This person isn't assigned to this project."),
    ):
        r = edit(client, ws_id, project, admin, task, title="Not saved", owner_id=str(owner_id))
        assert (r.status_code, r.json()["detail"]) == (code, detail)
    assert state(project, task) == before

    # Leaving the owner out keeps them, and null unassigns the task.
    assert edit(client, ws_id, project, admin, task, title="Kept").json()["owner"]["user_id"] == p["manager"].id
    r = edit(client, ws_id, project, admin, task, version=2, owner_id=None)
    assert r.status_code == 200 and r.json()["owner"] is None
    # An old owner who couldn't be chosen now doesn't stop other edits.
    set_task(task, owner_id=uuid.UUID(p["viewer"].id))
    r = edit(client, ws_id, project, admin, task, version=3, title="Still editable", owner_id=p["viewer"].id)
    assert r.status_code == 200 and r.json()["owner"]["user_id"] == p["viewer"].id


# ---------- status and the Done rule ----------

@EITHER_WAY
def test_status_times(client, team, project, how):
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"])["id"]
    started = None
    for version, status in enumerate(("in_progress", "done", "todo", "in_review"), start=1):
        assert set_status(how, client, ws_id, project, p["manager"], task, status, version).status_code == 200
        saved = task_row(task)
        started = started or saved.started_at
        assert saved.started_at == started is not None  # kept, even back in To do
        assert (saved.completed_at is not None) == (status == "done")
        assert saved.version == version + 1
    assert [log.action for log in task_logs(project)[1:]] == ["updated" if how == "edit" else "moved"] * 4


@EITHER_WAY
def test_finishing_a_parent_needs_its_subtasks_closed(client, team, project, how):
    ws_id, p = team
    admin = p["admin"]
    parent = make_task(client, ws_id, project, admin, title="Parent")["id"]
    subs = [make_task(client, ws_id, project, admin, title=title, parent_id=parent, status=status)["id"]
            for title, status in (("One", "todo"), ("Two", "in_review"), ("Done already", "done"))]
    deleted = make_task(client, ws_id, project, admin, parent_id=parent)["id"]
    set_task(deleted, deleted_at=datetime.now(UTC))
    before, log_count = state(project, parent, *subs), len(task_logs(project))
    r = set_status(how, client, ws_id, project, p["manager"], parent, "done")
    assert r.status_code == 409 and r.json()["detail"] == OPEN_SUBTASKS
    assert state(project, parent, *subs) == before

    r = set_status(how, client, ws_id, project, p["manager"], parent, "done", close_subtasks=True)
    assert r.status_code == 200 and (r.json()["subtasks_done"], r.json()["subtasks_total"]) == (3, 3)
    saved = [task_row(t) for t in (parent, *subs, deleted)]
    assert [(t.status, t.version) for t in saved] == [
        ("done", 2), ("done", 2), ("done", 2), ("done", 1), ("todo", 1)]
    assert all(t.completed_at and t.started_at for t in saved[:4])
    assert column(client, ws_id, project, admin, "done")[0] == "Done already"
    assert len({t.position for t in saved[:4]}) == 4
    logs = task_logs(project)[log_count:]
    assert {str(log.task_id) for log in logs} == {parent, *subs[:2]} and len(logs) == 3
    assert len({log.request_id for log in logs}) == 1 and logs[0].request_id is not None


@EITHER_WAY
def test_reopening_a_subtask_reopens_its_done_parent(client, team, project, how):
    ws_id, p = team
    parent = make_task(client, ws_id, project, p["admin"], status="done")["id"]
    sub = make_task(client, ws_id, project, p["admin"], parent_id=parent, status="done")["id"]
    before = len(task_logs(project))
    assert set_status(how, client, ws_id, project, p["manager"], sub, "in_progress").status_code == 200
    saved, opened = task_row(parent), task_row(sub)
    assert (saved.status, saved.version, saved.completed_at) == ("in_progress", 2, None)
    assert saved.position != opened.position  # both are now in the same column
    logs = task_logs(project)[before:]
    assert {str(log.task_id) for log in logs} == {parent, sub} and len(logs) == 2
    assert all(log.changes == {"status": {"old": "done", "new": "in_progress"}} for log in logs)
    assert logs[0].request_id == logs[1].request_id is not None
    # Finishing the last subtask doesn't finish the parent.
    assert set_status(how, client, ws_id, project, p["manager"], sub, "done", 2).status_code == 200
    assert task_row(parent).status == "in_progress"


@EITHER_WAY
def test_new_subtask_while_the_parent_is_being_finished(client, team, project, how):
    """Whichever goes first, a Done parent never has open subtasks."""
    ws_id, p = team
    admin = p["admin"]

    def add_first(parent):
        return lambda db: change_in(db, ws_id, project, admin, lambda *args: service.create_task(
            *args, TaskCreate(title="New", parent_id=uuid.UUID(parent))))

    refused = make_task(client, ws_id, project, admin)["id"]
    r = overlap(add_first(refused), lambda: set_status(how, client, ws_id, project, p["manager"], refused, "done"))
    assert r.status_code == 409 and r.json()["detail"] == OPEN_SUBTASKS

    finished = make_task(client, ws_id, project, admin)["id"]
    r = overlap(lambda db: change_in(db, ws_id, project, admin, lambda *args: service.update_task(
        *args, uuid.UUID(finished), TaskUpdate(version=1, status="done"))),
        lambda: create_task(client, ws_id, project, p["manager"], parent_id=finished))
    assert r.status_code == 201
    assert (task_row(finished).status, task_row(finished).version) == ("in_progress", 3)


# ---------- moves ----------

def test_card_order(client, team, project):
    """Reordering doesn't change the version. Moving to another column does."""
    ws_id, p = team
    by = p["manager"]
    ids = {name: make_task(client, ws_id, project, p["admin"], title=name)["id"] for name in "ABCD"}

    def check(name, status, version, expected, **body):
        r = move(client, ws_id, project, by, ids[name], status, version, **body)
        assert r.status_code == 200, r.text
        assert "".join(column(client, ws_id, project, by, status)) == expected
        return r.json()["version"]

    assert check("D", "todo", 1, "DABC", after_id=None) == 1  # top
    old = task_logs(project)[-1]
    assert old.action == "moved" and list(old.changes) == ["position"] and old.request_id is None
    assert old.changes["position"]["new"] == task_row(ids["D"]).position
    assert check("D", "todo", 1, "ADBC", after_id=ids["A"]) == 1  # middle
    assert check("A", "todo", 1, "DBCA", after_id=ids["C"]) == 1  # end
    assert check("B", "done", 1, "B") == 2  # another column
    assert check("C", "done", 1, "CB", after_id=None) == 2
    assert check("A", "done", 1, "CAB", after_id=ids["C"]) == 2
    assert check("D", "done", 1, "CABD") == 2
    assert task_logs(project)[-1].changes == {"status": {"old": "todo", "new": "done"}}

    # Already there: nothing changes.
    before = state(project, *ids.values())
    assert check("C", "done", 2, "CABD", after_id=None) == 2
    assert check("A", "done", 2, "CABD", after_id=ids["C"]) == 2
    assert check("D", "done", 2, "CABD", after_id=ids["B"]) == 2
    assert check("A", "done", 2, "CABD") == 2  # leaving out after_id keeps its place in the same column
    assert state(project, *ids.values()) == before


def test_bad_after_id(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    task, other_column, deleted = (make_task(client, ws_id, project, admin, status=status)["id"]
                                   for status in ("todo", "done", "todo"))
    sub = make_task(client, ws_id, project, admin, parent_id=task)["id"]
    set_task(deleted, deleted_at=datetime.now(UTC))
    other_project = make_project(client, ws_id, admin, key="OTHER")["id"]
    elsewhere = make_task(client, ws_id, other_project, admin)["id"]
    before = state(project, task, sub)
    for after_id in (task, other_column, deleted, elsewhere, str(uuid.uuid4())):
        r = move(client, ws_id, project, admin, task, "todo", after_id=after_id)
        assert r.status_code == 409 and r.json()["detail"] == BOARD_CHANGED
    # It isn't in Done yet, even though this request would close it.
    r = move(client, ws_id, project, admin, task, "done", after_id=sub, close_subtasks=True)
    assert r.status_code == 409 and r.json()["detail"] == BOARD_CHANGED
    assert state(project, task, sub) == before


def test_closing_subtasks_keeps_the_chosen_place(client, team, project):
    ws_id, p = team
    first = make_task(client, ws_id, project, p["admin"], title="First", status="done")["id"]
    parent = make_task(client, ws_id, project, p["admin"], title="Parent")["id"]
    make_task(client, ws_id, project, p["admin"], title="Sub", parent_id=parent)
    r = move(client, ws_id, project, p["manager"], parent, "done", after_id=first, close_subtasks=True)
    assert r.status_code == 200
    assert column(client, ws_id, project, p["admin"], "done") == ["First", "Parent", "Sub"]


@pytest.mark.parametrize("status", ["todo", "done"], ids=["same column", "another column"])
def test_two_moves_to_the_same_place_at_once(client, team, project, status):
    """They never get the same position."""
    ws_id, p = team
    first = make_task(client, ws_id, project, p["admin"], title="First", status=status)["id"]
    make_task(client, ws_id, project, p["admin"], title="Next", status=status)
    a, b = (make_task(client, ws_id, project, p["admin"], title=title)["id"] for title in "AB")
    responses = race(lambda db: hold_project(db, project), [
        lambda: move(client, ws_id, project, p["admin"], a, status, after_id=first),
        lambda: move(client, ws_id, project, p["manager"], b, status, after_id=first),
    ])
    assert [r.status_code for r in responses] == [200, 200]
    cards = [t for t in list_tasks(client, ws_id, project, p["admin"]) if t["status"] == status]
    assert len({t["position"] for t in cards}) == 4
    assert (cards[0]["title"], {t["title"] for t in cards[1:3]}, cards[3]["title"]) == ("First", {"A", "B"}, "Next")


# ---------- who may change tasks ----------

@EITHER_WAY
def test_access(client, person, team, project, how):
    """People who lose their role while waiting are in test_current_role.py."""
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"])["id"]
    sibling = make_project(client, ws_id, p["admin"], key="OTHER")["id"]
    deleted = make_task(client, ws_id, project, p["admin"])["id"]
    set_task(deleted, deleted_at=datetime.now(UTC))
    before = state(project, task)

    def change(by, project_id=project, task_id=task):
        r = set_status(how, client, ws_id, project_id, by, task_id, "done")
        return r.status_code, r.json()["detail"]

    nobody = Person("", "", {})
    assert change(nobody)[0] == 401
    assert change(person("Outsider"))[0] == 404
    assert change(p["member"]) == (404, "Project not found")
    assert change(p["viewer"]) == (403, "Viewers can't make changes")
    for project_id, task_id in ((sibling, task), (project, deleted), (project, str(uuid.uuid4()))):
        assert change(p["admin"], project_id, task_id) == (404, "Task not found")
    set_archived(project)
    assert change(p["admin"]) == (409, "Restore this project before changing it.")
    assert state(project, task)[1] == before[1]
    assert saved_task(task) == (None, 1)


@EITHER_WAY
def test_project_viewer_cannot_change_tasks(client, team, project, how):
    """Even if they're a workspace member who manages another project."""
    ws_id, p = team
    add_person(ws_id, project, p["member"], "viewer")
    add_person(ws_id, make_project(client, ws_id, p["admin"], key="OTHER")["id"], p["member"], "manager")
    task = make_task(client, ws_id, project, p["admin"])["id"]
    before = state(project, task)
    r = set_status(how, client, ws_id, project, p["member"], task, "done")
    assert r.status_code == 403 and r.json()["detail"] == "Viewers can't make changes"
    assert state(project, task) == before
