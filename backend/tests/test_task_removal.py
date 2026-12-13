"""Deleting tasks, and task writes that lock several tasks while someone loses access."""
import uuid

import pytest
from sqlalchemy import select

from app.db.models import Membership, Task, User
from app.db.session import SessionLocal
from app.tasks import service
from app.tasks.schemas import TaskCreate
from tests.api_fixtures import (
    Person,
    add_person,
    add_task,
    change_member,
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
    set_archived,
    task_logs,
    task_row,
    tasks_url,
)


@pytest.fixture
def project(client, team):
    """The team's manager is a member of it, and the viewer is a viewer. The member isn't in it."""
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["manager"], "member")
    add_person(ws_id, project_id, p["viewer"], "viewer")
    return project_id


def remove(client, ws_id, project_id, by: Person, task_id):
    return client.delete(tasks_url(ws_id, project_id, task_id), headers=by.headers)


def in_db(db, ws_id, by: Person, run):
    """Call a service function as the API does, but don't commit."""
    actor = db.get(User, uuid.UUID(by.id))
    return run(db, actor, db.get(Membership, (uuid.UUID(ws_id), actor.id)))


# ---------- delete ----------

def test_deleting_a_parent_deletes_and_logs_its_family(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    parent = make_task(client, ws_id, project, admin, title="Parent")["id"]
    subs = [make_task(client, ws_id, project, admin, title=f"Sub {i}", parent_id=parent)["id"] for i in (1, 2)]
    old = add_task(ws_id, project, None, parent_id=parent, deleted=True)
    other = make_task(client, ws_id, project, admin, title="Other")
    old_row = task_row(old)

    assert remove(client, ws_id, project, p["manager"], parent).status_code == 204
    assert list_tasks(client, ws_id, project, p["viewer"]) == [other]
    for task_id in (parent, *subs):
        r = client.get(tasks_url(ws_id, project, task_id), headers=admin.headers)
        assert r.status_code == 404 and r.json()["detail"] == "Task not found"
    assert task_row(old).deleted_at == old_row.deleted_at
    assert project_version(project) == 1  # recalculating its dates doesn't change it

    logs = [log for log in task_logs(project) if log.action == "deleted"]
    assert sorted((str(log.task_id), log.changes["title"]) for log in logs) == sorted(
        [(parent, "Parent"), (subs[0], "Sub 1"), (subs[1], "Sub 2")])
    assert all(set(log.changes) == {"number", "title"} for log in logs)
    assert len({log.request_id for log in logs}) == 1 and logs[0].request_id is not None
    assert {str(log.actor_id) for log in logs} == {p["manager"].id}

    before = saved_project(project)
    assert remove(client, ws_id, project, admin, parent).status_code == 404
    assert saved_project(project) == before


def test_deleting_a_subtask_keeps_its_parent(client, team, project):
    ws_id, p = team
    parent = make_task(client, ws_id, project, p["admin"])["id"]
    sub, kept = (make_task(client, ws_id, project, p["admin"], parent_id=parent, status=s)["id"]
                 for s in ("done", "todo"))
    assert remove(client, ws_id, project, p["admin"], sub).status_code == 204
    tasks = {t["id"]: t for t in list_tasks(client, ws_id, project, p["admin"])}
    assert set(tasks) == {parent, kept}
    assert (tasks[parent]["subtasks_total"], tasks[parent]["subtasks_done"]) == (1, 0)


def test_access(client, person, team, project):
    ws_id, p = team
    outsider = person("Outsider")
    make_workspace(client, outsider)
    task = make_task(client, ws_id, project, p["admin"])["id"]
    sibling = make_project(client, ws_id, p["admin"], key="OTHER")["id"]
    before = saved_project(project)
    for by, project_id, code in ((None, project, 401), (outsider, project, 404), (p["member"], project, 404),
                                 (p["viewer"], project, 403), (p["admin"], sibling, 404)):
        r = client.delete(tasks_url(ws_id, project_id, task), headers=by.headers if by else {})
        assert r.status_code == code, by
    add_person(ws_id, project, p["member"], "viewer")  # a workspace member who views this project
    assert remove(client, ws_id, project, p["member"], task).status_code == 403
    assert saved_project(project) == before

    set_archived(project)
    assert remove(client, ws_id, project, p["admin"], task).status_code == 409
    assert task_row(task).deleted_at is None


def test_subtask_added_while_the_delete_waits(client, team, project):
    """The delete includes subtasks added after the user confirmed, and a new subtask can't
    end up under a deleted parent."""
    ws_id, p = team
    parent = make_task(client, ws_id, project, p["admin"])["id"]

    def add_subtask(db):
        in_db(db, ws_id, p["admin"], lambda *args: service.create_task(
            *args, uuid.UUID(project), TaskCreate(title="Late", parent_id=parent)))

    r = overlap(add_subtask, lambda: remove(client, ws_id, project, p["manager"], parent))
    assert r.status_code == 204
    assert list_tasks(client, ws_id, project, p["admin"]) == []

    parent = make_task(client, ws_id, project, p["admin"])["id"]
    r = overlap(lambda db: in_db(db, ws_id, p["admin"], lambda *args: service.delete_task(
        *args, uuid.UUID(project), uuid.UUID(parent))),
        lambda: make_subtask(client, ws_id, project, p["manager"], parent))
    assert r.status_code == 404 and r.json()["detail"] == "Parent task not found"
    assert list_tasks(client, ws_id, project, p["admin"]) == []


def make_subtask(client, ws_id, project_id, by: Person, parent):
    return client.post(tasks_url(ws_id, project_id), json={"title": "Late", "parent_id": parent}, headers=by.headers)


# ---------- losing access while tasks change ----------
# Losing access unassigns tasks without locking the project. Both sides must lock tasks in id
# order. A family's subtasks S1 < S2 < S3 belong to the person and S2 is held, so each request
# locks some tasks and then waits. With a different order they would deadlock, and PostgreSQL
# would cancel one of them. Deleting and changing an estimate lock every task in the project
# (`lock_schedule()`), because they recalculate dates, so they must use the same order too.

WRITES = ["close all and finish", "delete family", "reassign parent", "change estimate", "add link"]
CHANGES = ["workspace viewer", "leaves", "removed from project", "admin demoted"]
# What reassigning the parent to them returns once they've lost access.
REFUSED_OWNER = {"workspace viewer": (409, "Viewers can't own tasks."), "leaves": (404, "Member not found"),
                 "removed from project": (409, "This person isn't assigned to this project."),
                 "admin demoted": (409, "This person isn't assigned to this project.")}


@pytest.mark.parametrize("sent_first", ["write", "change"])
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("write", WRITES)
def test_losing_access_while_tasks_change(client, person, team, two_admins, project, write, change, sent_first):
    (ws_id, a, b), p = two_admins, team[1]
    owner = p["manager"]  # a workspace manager and a member of this project
    if change == "admin demoted":
        owner = person("Third Admin")
        join(client, ws_id, a, owner, "admin")
    s1, s2, s3, parent = sorted(str(uuid.uuid4()) for _ in range(4))
    add_task(ws_id, project, None, task_id=parent)
    for sub in (s1, s2, s3):
        add_task(ws_id, project, owner, task_id=sub, parent_id=parent)

    url = tasks_url(ws_id, project, parent)
    send_write = {
        "close all and finish": lambda: client.patch(
            url, json={"version": 1, "status": "done", "close_subtasks": True}, headers=a.headers),
        "delete family": lambda: client.delete(url, headers=a.headers),
        "reassign parent": lambda: client.patch(url, json={"version": 1, "owner_id": owner.id}, headers=a.headers),
        "change estimate": lambda: client.patch(tasks_url(ws_id, project, s3), json={"version": 1, "estimate": 3},
                                                headers=a.headers),
        "add link": lambda: client.post(f"{tasks_url(ws_id, project, s3)}/links", json={"predecessor_id": s1},
                                        headers=a.headers),
    }[write]
    send_change = {
        "workspace viewer": lambda: change_member(client, ws_id, b, owner, "viewer"),
        "leaves": lambda: change_member(client, ws_id, b, owner, None),
        "removed from project": lambda: remove_person(client, ws_id, project, b, owner.id),
        "admin demoted": lambda: change_member(client, ws_id, b, owner, "member"),
    }[change]

    def hold(db):
        db.execute(select(Task.id).where(Task.id == uuid.UUID(s2)).with_for_update(key_share=True))

    requests = [send_write, send_change] if sent_first == "write" else [send_change, send_write]
    responses = dict(zip(["write", "change"] if sent_first == "write" else ["change", "write"],
                         race(hold, requests), strict=True))
    assert responses["change"].status_code in (200, 204), responses["change"].text
    r = responses["write"]
    if write == "reassign parent" and sent_first == "change":
        assert (r.status_code, r.json()["detail"]) == REFUSED_OWNER[change]
    elif write == "change estimate" and sent_first == "change":
        # Unassigning S3 changed its version. The edit still locked every task, in id order, first.
        assert (r.status_code, r.json()["detail"]) == (409, "Someone else changed this task. Reload and try again.")
    else:
        assert r.status_code == {"delete family": 204, "add link": 201}.get(write, 200), r.text

    with SessionLocal() as db:
        owned = db.scalars(select(Task.id).where(Task.project_id == uuid.UUID(project),
                                                 Task.owner_id == uuid.UUID(owner.id), Task.deleted_at.is_(None)))
        assert list(owned) == []
    if write == "close all and finish":
        assert {task_row(t).status for t in (parent, s1, s2, s3)} == {"done"}
    if write == "change estimate" and sent_first == "write":  # S3 takes 3 days, so its parent does too
        assert (task_row(s3).estimate, task_row(parent).scheduled_end) == (3, task_row(s3).scheduled_end)
