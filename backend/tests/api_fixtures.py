"""Fixtures and helpers shared by the API tests: users, a team with every role, invites,
projects and their people, tasks, comments, role changes, and requests at the same moment.

conftest.py loads this as a pytest plugin, so tests use the fixtures without importing them.
Import the helpers and `Person` with `from tests.api_fixtures import ...`.
"""
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update

from app.db.models import (
    ActivityLog,
    Comment,
    CommentMention,
    Invitation,
    Membership,
    Project,
    ProjectMember,
    Task,
    User,
    Workspace,
)
from app.db.session import SessionLocal, engine
from app.main import app

PASSWORD = "correct-horse-battery"


# ---------- people and workspaces ----------

@dataclass
class Person:
    id: str
    email: str
    headers: dict


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def person(client):
    """Make users; afterwards delete their workspaces first (last-admin trigger), then them."""
    made: list[str] = []

    def _make(name="Sara Khan", email=None) -> Person:
        email = email or f"team-{uuid.uuid4().hex[:10]}@acme-test.com"
        made.append(email)
        r = client.post("/api/auth/signup", json={"email": email, "password": PASSWORD, "full_name": name})
        assert r.status_code == 201
        body = r.json()
        return Person(body["user"]["id"], email, {"Authorization": f"Bearer {body['access_token']}"})

    yield _make
    with SessionLocal() as db:
        ids = list(db.scalars(select(User.id).where(User.email.in_(made))))
        db.execute(delete(Workspace).where(Workspace.created_by.in_(ids)))
        db.execute(delete(User).where(User.id.in_(ids)))
        db.commit()


@pytest.fixture
def team(client, person):
    """An admin with a workspace, plus a manager, a member and a viewer who joined by invite."""
    admin = person("Sara Admin")
    ws = client.post("/api/workspaces", json={"name": "Acme", "slug": f"acme-{uuid.uuid4().hex[:8]}"},
                     headers=admin.headers).json()
    people = {"admin": admin}
    for role in ("manager", "member", "viewer"):
        p = person(f"{role.title()} Person")
        join(client, ws["id"], admin, p, role)
        people[role] = p
    return ws["id"], people

@pytest.fixture
def two_admins(client, person, team):
    """The team's workspace and its only two admins, with the lower user id first."""
    ws_id, p = team
    boss = person("Bilal Boss")
    join(client, ws_id, p["admin"], boss, "admin")
    return ws_id, *sorted([p["admin"], boss], key=lambda a: a.id)


# ---------- role changes ----------

def change_member(client, ws_id, by: Person, target: Person, role):
    """`by` changes the target's role through the API, or removes them if `role` is None."""
    url = f"/api/workspaces/{ws_id}/members/{target.id}"
    if role is None:
        return client.delete(url, headers=by.headers)
    return client.patch(url, json={"role": role}, headers=by.headers)


def role_sql(ws_id, p: Person, role):
    """SQL that changes someone's role, or removes them if `role` is None.
    The app isn't used, so nothing is logged and a role change keeps their assignments."""
    match = Membership.workspace_id == uuid.UUID(ws_id), Membership.user_id == uuid.UUID(p.id)
    return delete(Membership).where(*match) if role is None else update(Membership).where(*match).values(role=role)


def set_role(ws_id, p: Person, role):
    with SessionLocal() as db:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))  # fail if a waiting request holds their membership
        db.execute(role_sql(ws_id, p, role))
        db.commit()


def lock_member(db, ws_id, p: Person):
    db.execute(select(Membership.user_id).where(
        Membership.workspace_id == uuid.UUID(ws_id), Membership.user_id == uuid.UUID(p.id)).with_for_update())


# ---------- invites ----------

def invite(client, ws_id, by: Person, email, role="member"):
    return client.post(f"/api/workspaces/{ws_id}/invitations", json={"email": email, "role": role},
                       headers=by.headers)


def join(client, ws_id, by: Person, p: Person, role):
    """`by` invites `p`, who accepts."""
    token = invite(client, ws_id, by, p.email, role).json()["token"]
    r = client.post(f"/api/invitations/{token}/accept", headers=p.headers)
    assert r.status_code == 200 and r.json()["role"] == role


def expire(inv_id):
    with SessionLocal() as db:
        db.execute(update(Invitation).where(Invitation.id == uuid.UUID(inv_id))
                   .values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        db.commit()


def saved_state(ws_id):
    """Every invite row plus the invite log rows, to prove a refused request changed nothing."""
    with SessionLocal() as db:
        columns = Invitation.__table__.c
        rows = db.execute(select(*columns).where(columns.workspace_id == uuid.UUID(ws_id)).order_by(columns.id))
        logs = db.scalars(select(ActivityLog.id).where(ActivityLog.workspace_id == uuid.UUID(ws_id),
                                                       ActivityLog.entity_type == "invitation")
                          .order_by(ActivityLog.id))
        return [tuple(r) for r in rows], list(logs)


# ---------- projects ----------

def project_url(ws_id, project_id=None):
    base = f"/api/workspaces/{ws_id}/projects"
    return f"{base}/{project_id}" if project_id else base


def project_body(**overrides):
    return {"name": "Website", "key": "WEB", "start_date": "2026-12-01",
            "target_end_date": "2026-12-31", **overrides}


def create_project(client, ws_id, by: Person, **overrides):
    return client.post(project_url(ws_id), json=project_body(**overrides), headers=by.headers)


def make_project(client, ws_id, by: Person, **overrides):
    r = create_project(client, ws_id, by, **overrides)
    assert r.status_code == 201, r.text
    return r.json()


def make_workspace(client, by: Person):
    r = client.post("/api/workspaces", json={"name": "Other", "slug": f"other-{uuid.uuid4().hex[:8]}"},
                    headers=by.headers)
    assert r.status_code == 201
    return r.json()["id"]


def set_project(project_id, **values):
    """Change a project directly in the database."""
    with SessionLocal() as db:
        db.execute(update(Project).where(Project.id == uuid.UUID(project_id)).values(**values))
        db.commit()


def set_archived(project_id):
    """Archive a project without using the API, so nothing is logged."""
    set_project(project_id, archived_at=datetime.now(UTC))


def add_person(ws_id, project_id, p: Person, role="manager"):
    """Give someone a project role without using the API, so nothing is logged."""
    with SessionLocal() as db:
        db.add(ProjectMember(workspace_id=uuid.UUID(ws_id), project_id=uuid.UUID(project_id),
                             user_id=uuid.UUID(p.id), role=role))
        db.commit()


def hold_project(db, project_id):
    """Take the same lock as a project or task write, without checking anyone's access."""
    return db.scalar(select(Project).where(Project.id == uuid.UUID(project_id))
                     .with_for_update(key_share=True).execution_options(populate_existing=True))


def list_projects(client, ws_id, by: Person, **params):
    r = client.get(project_url(ws_id), params=params, headers=by.headers)
    assert r.status_code == 200
    return r.json()


def get_project(client, ws_id, project_id, by: Person):
    r = client.get(project_url(ws_id, project_id), headers=by.headers)
    assert r.status_code == 200
    return r.json()


def project_version(project_id):
    with SessionLocal() as db:
        return db.scalar(select(Project.version).where(Project.id == uuid.UUID(project_id)))


def project_logs(project_id):
    with SessionLocal() as db:
        return list(db.scalars(select(ActivityLog).where(ActivityLog.project_id == uuid.UUID(project_id))
                               .order_by(ActivityLog.id)))


def saved_project(project_id):
    """The whole project row plus its log rows, to prove a request changed nothing."""
    columns = Project.__table__.c
    with SessionLocal() as db:
        row = db.execute(select(*columns).where(columns.id == uuid.UUID(project_id))).one()
    return tuple(row), [log.id for log in project_logs(project_id)]


# ---------- project people ----------

def person_url(ws_id, project_id, user_id):
    return f"{project_url(ws_id, project_id)}/people/{user_id}"


def set_person(client, ws_id, project_id, by: Person, user_id, role):
    return client.put(person_url(ws_id, project_id, user_id), json={"role": role}, headers=by.headers)


def remove_person(client, ws_id, project_id, by: Person, user_id):
    return client.delete(person_url(ws_id, project_id, user_id), headers=by.headers)


def saved_roles(*project_ids):
    """{(project id, user id): saved project role}, whatever the people's workspace roles are."""
    with SessionLocal() as db:
        rows = db.execute(select(ProjectMember.project_id, ProjectMember.user_id, ProjectMember.role)
                          .where(ProjectMember.project_id.in_([uuid.UUID(i) for i in project_ids])))
        return {(str(project_id), str(user_id)): role for project_id, user_id, role in rows}


def role_changes(project_id):
    """(who did it, whose role, old role, new role) for each project role log row, oldest first."""
    rows = []
    for log in project_logs(project_id):
        if "person" in log.changes:
            assert set(log.changes) == {"person", "role"}
            assert (log.entity_type, log.action, str(log.entity_id)) == ("project", "updated", project_id)
            assert log.request_id is not None
            person, role = log.changes["person"], log.changes["role"]
            assert [person[x] is None for x in ("old", "new")] == [role[x] is None for x in ("old", "new")]
            [user_id] = {person["old"], person["new"]} - {None}
            rows.append((str(log.actor_id), user_id, role["old"], role["new"]))
    return rows


# ---------- tasks ----------

def tasks_url(ws_id, project_id, task_id=None):
    base = f"{project_url(ws_id, project_id)}/tasks"
    return f"{base}/{task_id}" if task_id else base


def create_task(client, ws_id, project_id, by: Person, **body):
    return client.post(tasks_url(ws_id, project_id), json={"title": "Task", **body}, headers=by.headers)


def make_task(client, ws_id, project_id, by: Person, **body):
    r = create_task(client, ws_id, project_id, by, **body)
    assert r.status_code == 201, r.text
    return r.json()


def list_tasks(client, ws_id, project_id, by: Person):
    r = client.get(tasks_url(ws_id, project_id), headers=by.headers)
    assert r.status_code == 200
    return r.json()


def add_task(ws_id, project_id, owner: Person | None, *, task_id=None, parent_id=None, deleted=False):
    """Add a task directly, so it can be deleted or have any owner or id. Nothing is logged. Returns its id."""
    project = uuid.UUID(project_id)
    with SessionLocal() as db:
        # The same counter as the app, or the next task created through the API would reuse this number.
        table = Project.__table__
        number = db.scalar(update(table).where(table.c.id == project)
                           .values(next_task_number=table.c.next_task_number + 1)
                           .returning(table.c.next_task_number - 1))
        task = Task(id=uuid.UUID(task_id) if task_id else uuid.uuid4(), workspace_id=uuid.UUID(ws_id),
                    project_id=project, parent_id=uuid.UUID(parent_id) if parent_id else None,
                    number=number, title=f"Task {number}",
                    position=f"{50000000 + number}", owner_id=uuid.UUID(owner.id) if owner else None,
                    deleted_at=datetime.now(UTC) if deleted else None)
        db.add(task)
        db.commit()
        return str(task.id)


def saved_task(task_id):
    """(owner id or None, version)"""
    with SessionLocal() as db:
        owner, version = db.execute(select(Task.owner_id, Task.version)
                                    .where(Task.id == uuid.UUID(task_id))).one()
    return str(owner) if owner else None, version


def task_row(task_id):
    """The whole saved task."""
    with SessionLocal() as db:
        return db.get(Task, uuid.UUID(task_id))


def set_task(task_id, **values):
    """Change a task directly in the database, without changing its version."""
    with SessionLocal() as db:
        db.execute(update(Task.__table__).where(Task.__table__.c.id == uuid.UUID(task_id)).values(**values))
        db.commit()


def task_logs(project_id):
    """The project's task log rows, without `rescheduled` ones (see `schedule_logs()`)."""
    with SessionLocal() as db:
        return list(db.scalars(select(ActivityLog).where(
            ActivityLog.project_id == uuid.UUID(project_id), ActivityLog.entity_type == "task",
            ActivityLog.action != "rescheduled").order_by(ActivityLog.id)))


def schedule_logs(project_id):
    """The rows a recalculation wrote for the project's tasks whose dates moved."""
    with SessionLocal() as db:
        return list(db.scalars(select(ActivityLog).where(
            ActivityLog.project_id == uuid.UUID(project_id), ActivityLog.action == "rescheduled")
            .order_by(ActivityLog.id)))


@pytest.fixture
def worked_example(client, team):
    """The worked example from docs/how-it-works.md: Design 3 days, then Build 5 and Docs 2, then
    Test 2, starting Mon 2 Nov 2026 and ending on its target, Fri 13 Nov. Returns (project id,
    {title: task id}). The manager manages it, the member is a member, and the viewer views it."""
    ws_id, p = team
    admin = p["admin"]
    project = make_project(client, ws_id, admin, start_date="2026-11-02", target_end_date="2026-11-13")["id"]
    add_person(ws_id, project, p["manager"], "manager")
    add_person(ws_id, project, p["member"], "member")
    add_person(ws_id, project, p["viewer"], "viewer")
    ids = {title: make_task(client, ws_id, project, admin, title=title, estimate=days)["id"]
           for title, days in (("Design", 3), ("Build", 5), ("Docs", 2), ("Test", 2))}
    for before, after in (("Design", "Build"), ("Design", "Docs"), ("Build", "Test"), ("Docs", "Test")):
        r = client.post(f"{tasks_url(ws_id, project, ids[after])}/links", json={"predecessor_id": ids[before]},
                        headers=admin.headers)
        assert r.status_code == 201
    return project, ids


def preview_task(client, ws_id, project_id, task_id, by: Person, **body):
    return client.post(f"{tasks_url(ws_id, project_id, task_id)}/preview", json=body, headers=by.headers)


def everything(project_id):
    """The project, its log rows and every task row, to prove a request saved nothing."""
    with SessionLocal() as db:
        tasks = [repr(tuple(row)) for row in db.execute(
            select(Task.__table__).where(Task.project_id == uuid.UUID(project_id)).order_by(Task.id))]
    return saved_project(project_id), tasks


# ---------- comments ----------

def comments_url(ws_id, project_id, task_id, comment_id=None):
    base = f"{tasks_url(ws_id, project_id, task_id)}/comments"
    return f"{base}/{comment_id}" if comment_id else base


def mention(p: Person) -> str:
    """How the body stores a mention."""
    return f"@[{p.id}]"


def create_comment(client, ws_id, project_id, task_id, by: Person, body="Looks good"):
    return client.post(comments_url(ws_id, project_id, task_id), json={"body": body}, headers=by.headers)


def make_comment(client, ws_id, project_id, task_id, by: Person, body="Looks good"):
    r = create_comment(client, ws_id, project_id, task_id, by, body)
    assert r.status_code == 201, r.text
    return r.json()


def comment_rows(task_id):
    """Every saved comment on the task, deleted ones too, with its mention ids, to prove a
    request changed nothing."""
    with SessionLocal() as db:
        comments = db.scalars(select(Comment).where(Comment.task_id == uuid.UUID(task_id)).order_by(Comment.id))
        return [(str(c.id), c.body, c.edited_at, c.deleted_at,
                 sorted(str(u) for u in db.scalars(select(CommentMention.user_id)
                                                   .where(CommentMention.comment_id == c.id))))
                for c in comments]


def comment_logs(project_id):
    with SessionLocal() as db:
        return list(db.scalars(select(ActivityLog).where(
            ActivityLog.project_id == uuid.UUID(project_id), ActivityLog.entity_type == "comment")
            .order_by(ActivityLog.id)))


# ---------- requests at once ----------

def race(hold, requests, meanwhile=None):
    """Run `hold(db)` without committing. Then send the requests through the real API, each
    one only after PostgreSQL says all the earlier ones are waiting for a lock. Once they all
    wait, run `meanwhile()` and commit. Returns the responses in the order they were sent.

    A deadlock fails the test, because PostgreSQL cancels one of the requests.
    """
    waiting = text("SELECT count(*) FROM pg_stat_activity "
                   "WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0")
    # `db` is last so it closes first: if a check fails, the waiting requests can still finish.
    with (ThreadPoolExecutor(len(requests)) as pool,
          engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher,
          SessionLocal() as db):
        hold(db)
        db.flush()
        sent = []
        for request in requests:
            sent.append(pool.submit(request))
            deadline = time.monotonic() + 10
            while watcher.scalar(waiting) < len(sent):
                for done in sent:
                    if done.done():
                        pytest.fail(f"a request did not wait: {done.result()}")
                assert time.monotonic() < deadline, "a request was never blocked"
                time.sleep(0.02)
        if meanwhile:
            meanwhile()
        db.commit()
        return [request.result(timeout=10) for request in sent]


def overlap(first, second, meanwhile=None):
    """`race()` with one request: `second()` waits until `first(db)` is committed."""
    return race(first, [second], meanwhile)[0]
