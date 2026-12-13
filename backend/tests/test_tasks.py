"""Creating and viewing tasks: rules, logs, who may do it, and requests at the same moment."""
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import event

from app.db.models import Membership, User
from app.db.session import engine
from app.tasks import service
from app.tasks.schemas import TaskCreate
from app.team import service as team_service
from tests.api_fixtures import (
    Person,
    add_person,
    change_member,
    create_task,
    hold_project,
    join,
    list_tasks,
    make_project,
    make_task,
    make_workspace,
    overlap,
    project_version,
    race,
    remove_person,
    saved_project,
    saved_task,
    schedule_logs,
    set_archived,
    set_project,
    set_task,
    task_logs,
    task_row,
    tasks_url,
)

NOT_FOUND = "Project not found"
VIEWER = "Viewers can't make changes"
VIEWER_OWNER = "Viewers can't own tasks."


@pytest.fixture
def project(client, team):
    """The team's manager and viewer have the same role in it. The member isn't in it."""
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["manager"], "manager")
    add_person(ws_id, project_id, p["viewer"], "viewer")
    return project_id


def create_in(db, ws_id, project_id, by: Person, **body):
    """The same change as `create_task()`, but not committed."""
    actor = db.get(User, uuid.UUID(by.id))
    caller = db.get(Membership, (uuid.UUID(ws_id), actor.id))
    return service.create_task(db, actor, caller, uuid.UUID(project_id), TaskCreate(**body))[1]


# ---------- create and read ----------

def test_defaults(client, team, project):
    ws_id, p = team
    r = create_task(client, ws_id, project, p["manager"], title="  Design  ", description="  ")
    assert r.status_code == 201
    task = r.json()
    assert task == {
        "id": task["id"], "number": 1, "key": "WEB-1", "parent_id": None, "title": "Design",
        "description": None, "owner": None, "status": "todo", "priority": "medium", "estimate": 0,
        "estimate_unit": "days", "position": "50000000", "subtasks_total": 0, "subtasks_done": 0, "version": 1,
        # One working day from the project's start (Tue 1 Dec 2026), and alone, so critical.
        "kind": "task", "scheduled_start": "2026-12-01", "scheduled_end": "2026-12-01", "slack_days": 0,
        "is_critical": True, "start_no_earlier_than": None, "waits_for": [],
    }
    # It was committed, and a viewer can read it.
    assert list_tasks(client, ws_id, project, p["viewer"]) == [task]
    assert client.get(tasks_url(ws_id, project, task["id"]), headers=p["viewer"].headers).json() == task
    assert project_version(project) == 1  # so open project forms aren't out of date


def test_every_field_is_saved_and_logged(client, team, project):
    ws_id, p = team
    parent = make_task(client, ws_id, project, p["admin"])
    values = {"title": "Build", "description": "All of it", "parent_id": parent["id"], "status": "in_review",
              "priority": "urgent", "estimate": 1.25, "estimate_unit": "hours"}
    task = make_task(client, ws_id, project, p["manager"], **values, owner_id=p["admin"].id)
    assert task | values == task
    assert task["owner"] == {"user_id": p["admin"].id, "full_name": "Sara Admin"}
    log = task_logs(project)[-1]
    assert (log.action, str(log.entity_id), str(log.task_id)) == ("created", task["id"], task["id"])
    assert (str(log.workspace_id), str(log.actor_id)) == (ws_id, p["manager"].id)
    assert log.changes == {**values, "number": 2, "owner_id": p["admin"].id, "kind": "task"}
    # Its dates were calculated in the same change.
    [moved] = [row for row in schedule_logs(project) if str(row.task_id) == task["id"]]
    assert moved.request_id == log.request_id is not None


@pytest.mark.parametrize(("status", "started", "completed"), [
    ("todo", False, False), ("in_progress", True, False), ("in_review", True, False), ("done", True, True),
])
def test_status_times(client, team, project, status, started, completed):
    ws_id, p = team
    saved = task_row(make_task(client, ws_id, project, p["admin"], status=status)["id"])
    assert (saved.started_at is not None, saved.completed_at is not None) == (started, completed)


@pytest.mark.parametrize("body", [
    {"title": " "}, {"title": "x" * 201}, {"title": "a\0b"}, {"title": None},
    {"description": "x" * 5001}, {"description": "a\0b"},
    {"estimate": -1}, {"estimate": 9999.01}, {"estimate": 1.234}, {"estimate": "NaN"}, {"estimate_unit": "weeks"},
    {"status": "blocked"}, {"priority": "top"}, {"parent_id": "nope"}, {"owner_id": "nope"},
    {"version": 1}, {"kind": "phase"},
])
def test_invalid_input(client, team, project, body):
    ws_id, p = team
    before = saved_project(project)
    assert create_task(client, ws_id, project, p["admin"], **body).status_code == 422
    assert saved_project(project) == before  # not even a task number was used


def test_list_order_and_number_of_queries(client, team, project):
    """Cards are in order, deleted tasks are hidden, and more tasks don't need more queries."""
    ws_id, p = team

    def count_queries():
        queries = []

        def record(conn, cursor, statement, *args):
            queries.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            return list_tasks(client, ws_id, project, p["manager"]), len(queries)
        finally:
            event.remove(engine, "before_cursor_execute", record)

    first = make_task(client, ws_id, project, p["admin"], owner_id=p["admin"].id)
    _, few = count_queries()
    second = make_task(client, ws_id, project, p["admin"], owner_id=p["manager"].id)
    deleted = make_task(client, ws_id, project, p["admin"])
    sub = make_task(client, ws_id, project, p["admin"], parent_id=first["id"])
    set_task(second["id"], position="4")
    set_task(deleted["id"], deleted_at=datetime.now(UTC))
    listed, many = count_queries()
    assert [t["id"] for t in listed] == [second["id"], first["id"], sub["id"]]
    assert few == many
    r = client.get(tasks_url(ws_id, project, deleted["id"]), headers=p["admin"].headers)
    assert r.status_code == 404 and r.json()["detail"] == "Task not found"
    assert make_task(client, ws_id, project, p["admin"])["number"] == 5  # numbers aren't reused


# ---------- subtasks ----------

def test_progress_counts_saved_subtasks_only(client, team, project):
    ws_id, p = team
    parent = make_task(client, ws_id, project, p["admin"])
    subs = [make_task(client, ws_id, project, p["admin"], parent_id=parent["id"], status=status)
            for status in ("done", "todo", "done")]
    set_task(subs[2]["id"], deleted_at=datetime.now(UTC))
    shown = {t["id"]: (t["subtasks_done"], t["subtasks_total"]) for t in list_tasks(client, ws_id, project, p["admin"])}
    assert shown == {parent["id"]: (1, 2), subs[0]["id"]: (0, 0), subs[1]["id"]: (0, 0)}


def test_bad_parents(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    other = make_project(client, ws_id, admin, key="OTHER")["id"]
    elsewhere = make_task(client, ws_id, other, admin)["id"]
    parent = make_task(client, ws_id, project, admin)["id"]
    sub = make_task(client, ws_id, project, admin, parent_id=parent)["id"]
    deleted = make_task(client, ws_id, project, admin)["id"]
    set_task(deleted, deleted_at=datetime.now(UTC))
    before = saved_project(project)
    for parent_id in (str(uuid.uuid4()), elsewhere, deleted):
        r = create_task(client, ws_id, project, admin, parent_id=parent_id)
        assert r.status_code == 404 and r.json()["detail"] == "Parent task not found"
    r = create_task(client, ws_id, project, admin, parent_id=sub)
    assert r.status_code == 409 and r.json()["detail"] == "A subtask can't have subtasks."
    assert saved_project(project) == before


@pytest.mark.parametrize("status", ["todo", "in_progress", "done"])
def test_open_subtask_reopens_a_done_parent(client, team, project, status):
    ws_id, p = team
    parent = make_task(client, ws_id, project, p["admin"], status="done")
    started = task_row(parent["id"]).started_at
    before = len(task_logs(project))
    sub = make_task(client, ws_id, project, p["manager"], parent_id=parent["id"], status=status)
    saved, logs = task_row(parent["id"]), task_logs(project)[before:]
    if status == "done":
        assert (saved.status, saved.version, len(logs)) == ("done", 1, 1)
        return
    assert (saved.status, saved.version, saved.started_at, saved.completed_at) == ("in_progress", 2, started, None)
    assert [(log.action, str(log.task_id)) for log in logs] == [("updated", parent["id"]), ("created", sub["id"])]
    assert logs[0].changes == {"status": {"old": "done", "new": "in_progress"}}
    assert logs[0].request_id == logs[1].request_id is not None
    if status == "in_progress":  # both cards are now in the same column
        assert saved.position < sub["position"]


# ---------- owners ----------

def test_who_can_own_tasks(client, person, team, project):
    """Admins don't need a project role. For everyone else, only their role in this project counts."""
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    outsider, reader = person("Outsider"), person("Project Viewer")
    join(client, ws_id, admin, reader, "manager")
    add_person(ws_id, project, reader, "viewer")
    other = make_project(client, ws_id, admin, key="OTHER")["id"]
    for someone in (reader, member):  # managing another project doesn't help
        add_person(ws_id, other, someone, "manager")
    before = saved_project(project)
    for owner_id, code, detail in (
        (uuid.uuid4(), 404, "Member not found"), (outsider.id, 404, "Member not found"),
        (member.id, 409, "This person isn't assigned to this project."),
        (reader.id, 409, VIEWER_OWNER), (p["viewer"].id, 409, VIEWER_OWNER),
    ):
        r = create_task(client, ws_id, project, p["manager"], owner_id=str(owner_id))
        assert (r.status_code, r.json()["detail"]) == (code, detail)
    assert saved_project(project) == before

    add_person(ws_id, project, member, "member")
    for owner in (admin, p["manager"], member):
        task = make_task(client, ws_id, project, p["manager"], owner_id=owner.id)
        assert task["owner"]["user_id"] == owner.id


# ---------- access ----------

def test_access_on_every_route(client, person, team, project):
    ws_id, p = team
    outsider, reader, worker = person("Outsider"), person("Project Viewer"), person("Project Member")
    make_workspace(client, outsider)
    # Their project role decides, not their workspace role.
    join(client, ws_id, p["admin"], reader, "manager")
    join(client, ws_id, p["admin"], worker, "member")
    add_person(ws_id, project, reader, "viewer")
    add_person(ws_id, project, worker, "member")
    hidden_viewer = person("Unassigned Viewer")
    join(client, ws_id, p["admin"], hidden_viewer, "viewer")
    task_id = make_task(client, ws_id, project, p["admin"])["id"]

    def codes(by):
        headers = by.headers if by else {}
        return [client.get(tasks_url(ws_id, project), headers=headers).status_code,
                client.get(tasks_url(ws_id, project, task_id), headers=headers).status_code,
                client.post(tasks_url(ws_id, project), json={"title": "New"}, headers=headers).status_code]

    before = saved_project(project)
    assert codes(None) == [401, 401, 401]
    assert codes(outsider) == [404, 404, 404]
    assert codes(p["member"]) == [404, 404, 404]  # no role in this project
    assert codes(hidden_viewer) == [404, 404, 403]
    assert codes(p["viewer"]) == [200, 200, 403]
    assert codes(reader) == [200, 200, 403]
    assert create_task(client, ws_id, project, reader).json()["detail"] == VIEWER
    assert saved_project(project) == before
    for by in (p["admin"], p["manager"], worker):
        assert codes(by) == [200, 200, 201]


def test_wrong_projects_and_templates(client, team, project):
    """Even for an admin of both workspaces."""
    ws_id, p = team
    admin = p["admin"]
    task_id = make_task(client, ws_id, project, admin)["id"]
    sibling = make_project(client, ws_id, admin, key="OTHER")["id"]
    r = client.get(tasks_url(ws_id, sibling, task_id), headers=admin.headers)
    assert r.status_code == 404 and r.json()["detail"] == "Task not found"

    theirs = make_project(client, make_workspace(client, admin), admin)["id"]
    set_project(project, is_template=True)
    for project_id in (theirs, project, str(uuid.uuid4())):
        for r in (client.get(tasks_url(ws_id, project_id), headers=admin.headers),
                  client.get(tasks_url(ws_id, project_id, task_id), headers=admin.headers),
                  create_task(client, ws_id, project_id, admin)):
            assert r.status_code == 404 and r.json()["detail"] == NOT_FOUND


def test_archived_projects_are_read_only(client, team, project):
    ws_id, p = team
    task = make_task(client, ws_id, project, p["admin"])
    set_archived(project)
    before = saved_project(project)
    assert list_tasks(client, ws_id, project, p["viewer"]) == [task]
    r = create_task(client, ws_id, project, p["admin"])
    assert r.status_code == 409 and r.json()["detail"] == "Restore this project before changing it."
    assert saved_project(project) == before


# ---------- requests at the same moment ----------
# test_current_role.py tests callers who lose their role while waiting.

def test_two_creates_at_once(client, team, project):
    """They get different numbers and positions."""
    ws_id, p = team
    responses = race(lambda db: hold_project(db, project), [
        lambda: create_task(client, ws_id, project, p["admin"], title="A"),
        lambda: create_task(client, ws_id, project, p["manager"], title="B"),
    ])
    assert [r.status_code for r in responses] == [201, 201]
    tasks = list_tasks(client, ws_id, project, p["admin"])
    assert sorted(t["number"] for t in tasks) == [1, 2]
    assert len({t["position"] for t in tasks}) == 2
    assert project_version(project) == 1


def test_project_is_archived_first(client, team, project):
    ws_id, p = team

    def archive(db):
        hold_project(db, project).archived_at = datetime.now(UTC)

    r = overlap(archive, lambda: create_task(client, ws_id, project, p["admin"]))
    assert r.status_code == 409
    assert list_tasks(client, ws_id, project, p["admin"]) == []


LOSES_ACCESS = pytest.mark.parametrize("how", ["workspace viewer", "leaves", "removed from project"])


def lose_access(client, ws_id, project_id, by: Person, target: Person, how):
    if how == "removed from project":
        return remove_person(client, ws_id, project_id, by, target.id)
    return change_member(client, ws_id, by, target, "viewer" if how == "workspace viewer" else None)


@LOSES_ACCESS
def test_new_owner_loses_access_after_the_create(client, team, two_admins, project, how):
    """Losing access waits for the new task, then unassigns it."""
    (ws_id, a, b), owner = two_admins, team[1]["manager"]
    made = []
    r = overlap(lambda db: made.append(str(create_in(db, ws_id, project, a, title="New", owner_id=owner.id).id)),
                lambda: lose_access(client, ws_id, project, b, owner, how))
    assert r.status_code in (200, 204), r.text
    assert saved_task(made[0]) == (None, 2)


@pytest.mark.parametrize(("role", "code"), [("viewer", 409), (None, 404)])
def test_new_owner_loses_access_before_the_create(client, team, two_admins, project, role, code):
    """The create waits for the owner's membership, then uses their new role."""
    (ws_id, a, b), owner = two_admins, team[1]["manager"]

    def change(db):
        args = db, db.get(User, uuid.UUID(b.id)), uuid.UUID(ws_id), uuid.UUID(owner.id)
        if role is None:
            team_service.remove_member(*args)
        else:
            team_service.change_role(*args, role)

    r = overlap(change, lambda: create_task(client, ws_id, project, a, owner_id=owner.id))
    assert r.status_code == code, r.text
    assert list_tasks(client, ws_id, project, a) == []


@LOSES_ACCESS
def test_parent_owner_loses_access_while_the_parent_reopens(client, team, two_admins, project, how):
    """Both change the parent. Neither change is lost, and they don't deadlock."""
    (ws_id, a, b), owner = two_admins, team[1]["manager"]
    parent = make_task(client, ws_id, project, a, status="done", owner_id=owner.id)["id"]
    r = overlap(lambda db: create_in(db, ws_id, project, a, title="Sub", parent_id=parent),
                lambda: lose_access(client, ws_id, project, b, owner, how))
    assert r.status_code in (200, 204), r.text
    assert saved_task(parent) == (None, 3)  # reopened, then unassigned
    assert task_row(parent).status == "in_progress"
