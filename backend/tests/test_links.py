"""Waits-for links: adding and removing them, the rules, named loops, and who can change them.

test_scheduling.py checks the dates themselves; here, only that links move them. The project
starts on Tuesday 1 December 2026.
"""
import uuid
from itertools import pairwise

import pytest
from sqlalchemy import func, select

from app.db.models import ActivityLog, Dependency
from app.db.session import SessionLocal
from tests.api_fixtures import (
    Person,
    add_person,
    add_task,
    create_task,
    get_project,
    hold_project,
    make_project,
    make_task,
    race,
    set_archived,
    task_logs,
    tasks_url,
)


@pytest.fixture
def project(client, team):
    """The team's manager manages it and the viewer views it. The member isn't in it."""
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["manager"], "manager")
    add_person(ws_id, project_id, p["viewer"], "viewer")
    return project_id


def links_url(ws_id, project_id, task_id, predecessor_id=None):
    base = f"{tasks_url(ws_id, project_id, task_id)}/links"
    return f"{base}/{predecessor_id}" if predecessor_id else base


def add(client, ws_id, project_id, by: Person, task_id, predecessor_id):
    """`task_id` will wait for `predecessor_id`."""
    return client.post(links_url(ws_id, project_id, task_id), json={"predecessor_id": predecessor_id},
                       headers=by.headers)


def remove(client, ws_id, project_id, by: Person, task_id, predecessor_id):
    return client.delete(links_url(ws_id, project_id, task_id, predecessor_id), headers=by.headers)


def make_tasks(client, ws_id, project_id, by: Person, *titles, **body):
    return {title: make_task(client, ws_id, project_id, by, title=title, **body)["id"] for title in titles}


def saved_links(project_id):
    with SessionLocal() as db:
        return sorted((str(a), str(b)) for a, b in db.execute(
            select(Dependency.predecessor_id, Dependency.successor_id)
            .where(Dependency.project_id == uuid.UUID(project_id))))


def link_logs(project_id):
    with SessionLocal() as db:
        return list(db.scalars(select(ActivityLog).where(
            ActivityLog.project_id == uuid.UUID(project_id), ActivityLog.entity_type == "dependency")
            .order_by(ActivityLog.id)))


def refused(r, code, message):
    return (r.status_code, r.json()["detail"]) == (code, message)


# ---------- adding and removing ----------

def test_add_and_remove_move_dates_and_log_each_as_one_change(client, team, project):
    ws_id, p = team
    t = make_tasks(client, ws_id, project, p["admin"], "Design", "Build", estimate=2)

    r = add(client, ws_id, project, p["manager"], t["Build"], t["Design"])
    assert r.status_code == 201, r.text
    build = r.json()
    assert (build["waits_for"], build["scheduled_start"], build["version"]) == ([t["Design"]], "2026-12-03", 1)
    assert get_project(client, ws_id, project, p["viewer"])["projected_end_date"] == "2026-12-04"
    [created] = link_logs(project)
    assert (created.action, str(created.task_id), str(created.actor_id)) == ("created", t["Build"], p["manager"].id)
    assert created.changes == {"predecessor": t["Design"], "successor": t["Build"]}
    with SessionLocal() as db:  # Build's rescheduled row is part of the same change
        same_change = db.scalar(select(func.count()).select_from(ActivityLog).where(
            ActivityLog.request_id == created.request_id, ActivityLog.action == "rescheduled"))
    assert same_change == 1

    assert remove(client, ws_id, project, p["manager"], t["Build"], t["Design"]).status_code == 204
    assert saved_links(project) == []
    assert get_project(client, ws_id, project, p["viewer"])["projected_end_date"] == "2026-12-02"
    deleted = link_logs(project)[-1]
    assert (deleted.action, deleted.changes) == ("deleted", created.changes)
    assert refused(remove(client, ws_id, project, p["manager"], t["Build"], t["Design"]),
                   404, "These tasks aren't linked.")


@pytest.mark.parametrize(("case", "code", "message"), [
    ("itself", 409, "A task can't wait for itself."),
    ("twice", 409, "This task already waits for that one."),
    ("parent waits", 409, "Only tasks without subtasks can be linked."),
    ("waits for parent", 409, "Only tasks without subtasks can be linked."),
    ("deleted", 404, "The task to wait for wasn't found."),
    ("other project", 404, "The task to wait for wasn't found."),
])
def test_refused_links(client, team, project, case, code, message):
    ws_id, p = team
    admin = p["admin"]
    t = make_tasks(client, ws_id, project, admin, "A", "B", "Parent")
    make_task(client, ws_id, project, admin, title="Sub", parent_id=t["Parent"])
    assert add(client, ws_id, project, admin, t["B"], t["A"]).status_code == 201
    other = make_project(client, ws_id, admin, key="OTH")["id"]
    task, predecessor = {
        "itself": (t["A"], t["A"]),
        "twice": (t["B"], t["A"]),
        "parent waits": (t["Parent"], t["A"]),
        "waits for parent": (t["A"], t["Parent"]),
        "deleted": (t["A"], add_task(ws_id, project, None, deleted=True)),
        "other project": (t["A"], make_task(client, ws_id, other, admin)["id"]),
    }[case]
    before = saved_links(project)
    assert refused(add(client, ws_id, project, admin, task, predecessor), code, message)
    assert saved_links(project) == before


@pytest.mark.parametrize("size", [2, 3, 5])
def test_loops_are_refused_and_named(client, team, project, size):
    """T2 waits for T1, T3 for T2, and so on. T1 waiting for the last one would close the loop."""
    ws_id, p = team
    ids = list(make_tasks(client, ws_id, project, p["admin"], *[f"T{i}" for i in range(1, size + 1)]).values())
    for before, after in pairwise(ids):
        assert add(client, ws_id, project, p["admin"], after, before).status_code == 201
    links = saved_links(project)

    r = add(client, ws_id, project, p["admin"], ids[0], ids[-1])
    names = [f"WEB-{i} T{i}" for i in range(size, 0, -1)]  # the last one waits for ... T1 waits for the last one
    assert refused(r, 409, f"Can't link: {' → '.join([*names, names[0]])} would form a loop.")
    assert saved_links(project) == links


def test_linked_tasks_cant_get_subtasks(client, team, project):
    ws_id, p = team
    t = make_tasks(client, ws_id, project, p["admin"], "A", "B")
    assert add(client, ws_id, project, p["admin"], t["B"], t["A"]).status_code == 201
    for parent in t.values():
        r = create_task(client, ws_id, project, p["admin"], parent_id=parent)
        assert refused(r, 409, "Remove this task's links before adding subtasks.")


def test_deleting_a_task_removes_its_links_and_moves_the_rest(client, team, project):
    ws_id, p = team
    t = make_tasks(client, ws_id, project, p["admin"], "Design", "Build", "Test", estimate=2)
    add(client, ws_id, project, p["admin"], t["Build"], t["Design"])
    add(client, ws_id, project, p["admin"], t["Test"], t["Build"])

    assert client.delete(tasks_url(ws_id, project, t["Build"]), headers=p["manager"].headers).status_code == 204
    assert saved_links(project) == []
    test = client.get(tasks_url(ws_id, project, t["Test"]), headers=p["viewer"].headers).json()
    assert (test["waits_for"], test["scheduled_start"]) == ([], "2026-12-01")
    deleted = task_logs(project)[-1]
    assert {(log.action, log.request_id) for log in link_logs(project)[-2:]} == {("deleted", deleted.request_id)}


# ---------- who can change links ----------

@pytest.mark.parametrize("route", ["add", "remove"])
@pytest.mark.parametrize(("who", "code"), [
    ("nobody", 401), ("outsider", 404), ("member", 404), ("viewer", 403), ("archived", 409),
], ids=["no login", "outsider", "not in project", "viewer", "archived"])
def test_who_can_change_links(client, person, team, project, route, who, code):
    """Admins and the project's managers and members can, in active projects (see the tests above)."""
    ws_id, p = team
    t = make_tasks(client, ws_id, project, p["admin"], "A", "B", "C")
    assert add(client, ws_id, project, p["admin"], t["B"], t["A"]).status_code == 201
    by = {"nobody": Person("", "", {}), "outsider": person("Out Sider")}.get(who) or p.get(who, p["manager"])
    if who == "archived":
        set_archived(project)
    before = saved_links(project)
    if route == "add":
        r = add(client, ws_id, project, by, t["C"], t["B"])
    else:
        r = remove(client, ws_id, project, by, t["B"], t["A"])
    assert r.status_code == code, r.text
    assert saved_links(project) == before


# ---------- changes at the same moment ----------

def test_two_links_that_together_form_a_loop(client, team, project):
    """Each is fine alone. The second waits for the project lock, then sees the first and is refused."""
    ws_id, p = team
    t = make_tasks(client, ws_id, project, p["admin"], "A", "B")
    responses = race(lambda db: hold_project(db, project), [
        lambda: add(client, ws_id, project, p["admin"], t["B"], t["A"]),
        lambda: add(client, ws_id, project, p["manager"], t["A"], t["B"]),
    ])
    assert sorted(r.status_code for r in responses) == [201, 409]
    loser = next(r for r in responses if r.status_code == 409)
    assert loser.json()["detail"].startswith("Can't link: ")
    assert len(saved_links(project)) == 1
