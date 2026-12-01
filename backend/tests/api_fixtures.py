"""Fixtures and helpers shared by the API tests: users, a team with every role, invites,
projects, role changes, and requests at the same moment.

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
    Invitation,
    Membership,
    Project,
    ProjectManager,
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


def add_manager(ws_id, project_id, p: Person):
    """Assign a manager without using the API, so nothing is logged."""
    with SessionLocal() as db:
        db.add(ProjectManager(workspace_id=uuid.UUID(ws_id), project_id=uuid.UUID(project_id),
                              user_id=uuid.UUID(p.id)))
        db.commit()


def list_projects(client, ws_id, by: Person, **params):
    r = client.get(project_url(ws_id), params=params, headers=by.headers)
    assert r.status_code == 200
    return r.json()


def get_project(client, ws_id, project_id, by: Person):
    r = client.get(project_url(ws_id, project_id), headers=by.headers)
    assert r.status_code == 200
    return r.json()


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
