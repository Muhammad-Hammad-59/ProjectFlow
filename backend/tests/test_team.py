import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from app.db.models import ActivityLog, Invitation, Membership, User, Workspace
from app.db.session import SessionLocal
from app.main import app

PASSWORD = "correct-horse-battery"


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
    """An admin with a workspace, plus a member and a viewer who joined by invite."""
    admin = person("Sara Admin")
    ws = client.post("/api/workspaces", json={"name": "Acme", "slug": f"acme-{uuid.uuid4().hex[:8]}"},
                     headers=admin.headers).json()
    people = {"admin": admin}
    for role in ("member", "viewer"):
        p = person(f"{role.title()} Person")
        join(client, ws["id"], admin, p, role)
        people[role] = p
    return ws["id"], people


def invite(client, ws_id, by: Person, email, role="member"):
    return client.post(f"/api/workspaces/{ws_id}/invitations", json={"email": email, "role": role},
                       headers=by.headers)


def join(client, ws_id, by: Person, p: Person, role):
    """`by` invites `p`, who accepts."""
    token = invite(client, ws_id, by, p.email, role).json()["token"]
    r = client.post(f"/api/invitations/{token}/accept", headers=p.headers)
    assert r.status_code == 200 and r.json()["role"] == role


# ---------- inviting and joining ----------

def test_invite_preview_and_accept(client, person, team):
    ws_id, p = team
    ali = person("Ali Raza")
    r = invite(client, ws_id, p["admin"], ali.email.upper(), "viewer")
    assert r.status_code == 201
    body = r.json()
    assert body["email"] == ali.email and body["role"] == "viewer" and body["token"]
    assert body["invited_by_name"] == "Sara Admin"

    preview = client.get(f"/api/invitations/{body['token']}").json()  # no login needed
    assert preview["workspace_name"] == "Acme" and preview["inviter_name"] == "Sara Admin"
    assert preview["status"] == "open" and preview["role"] == "viewer"

    joined = client.post(f"/api/invitations/{body['token']}/accept", headers=ali.headers)
    assert joined.status_code == 200
    assert joined.json()["id"] == ws_id and joined.json()["role"] == "viewer"
    assert client.get(f"/api/invitations/{body['token']}").json()["status"] == "accepted"

    # A used link can't be used again.
    assert client.post(f"/api/invitations/{body['token']}/accept", headers=ali.headers).status_code == 410


def test_token_is_stored_hashed(client, person, team):
    ws_id, p = team
    token = invite(client, ws_id, p["admin"], "hash@acme-test.com").json()["token"]
    with SessionLocal() as db:
        stored = db.scalar(select(Invitation.token_hash).where(Invitation.email == "hash@acme-test.com",
                                                               Invitation.workspace_id == uuid.UUID(ws_id)))
    assert stored and stored != token


def test_accept_with_other_email_is_forbidden(client, person, team):
    ws_id, p = team
    token = invite(client, ws_id, p["admin"], "someone-else@acme-test.com").json()["token"]
    r = client.post(f"/api/invitations/{token}/accept", headers=person("Intruder").headers)
    assert r.status_code == 403
    assert r.json()["detail"] == "This invite is for someone-else@acme-test.com"


def test_accept_requires_login(client, team):
    ws_id, p = team
    token = invite(client, ws_id, p["admin"], "x@acme-test.com").json()["token"]
    assert client.post(f"/api/invitations/{token}/accept").status_code == 401


def test_bad_token(client, person):
    assert client.get("/api/invitations/nope").status_code == 404
    assert client.post("/api/invitations/nope/accept", headers=person().headers).status_code == 404


def test_expired_invite(client, person, team):
    ws_id, p = team
    ali = person("Ali")
    body = invite(client, ws_id, p["admin"], ali.email).json()
    with SessionLocal() as db:
        db.execute(update(Invitation).where(Invitation.id == uuid.UUID(body["id"]))
                   .values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        db.commit()
    assert client.get(f"/api/invitations/{body['token']}").json()["status"] == "expired"
    r = client.post(f"/api/invitations/{body['token']}/accept", headers=ali.headers)
    assert r.status_code == 410 and r.json()["detail"] == "This invite link has expired"


def test_reinvite_replaces_old_link(client, person, team):
    ws_id, p = team
    ali = person("Ali")
    old = invite(client, ws_id, p["admin"], ali.email).json()["token"]
    new = invite(client, ws_id, p["admin"], ali.email, "viewer").json()["token"]
    assert client.get(f"/api/invitations/{old}").json()["status"] == "revoked"
    assert client.post(f"/api/invitations/{old}/accept", headers=ali.headers).status_code == 410
    pending = client.get(f"/api/workspaces/{ws_id}/invitations", headers=p["admin"].headers).json()
    assert [i["email"] for i in pending].count(ali.email) == 1
    assert client.post(f"/api/invitations/{new}/accept", headers=ali.headers).json()["role"] == "viewer"


def test_renew_and_revoke(client, person, team):
    ws_id, p = team
    ali = person("Ali")
    first = invite(client, ws_id, p["admin"], ali.email).json()
    renewed = client.post(f"/api/workspaces/{ws_id}/invitations/{first['id']}/renew", headers=p["admin"].headers)
    assert renewed.status_code == 201 and renewed.json()["token"] != first["token"]
    assert client.get(f"/api/invitations/{first['token']}").json()["status"] == "revoked"

    r = client.delete(f"/api/workspaces/{ws_id}/invitations/{renewed.json()['id']}", headers=p["admin"].headers)
    assert r.status_code == 204
    assert client.post(f"/api/invitations/{renewed.json()['token']}/accept", headers=ali.headers).status_code == 410
    assert client.get(f"/api/workspaces/{ws_id}/invitations", headers=p["admin"].headers).json() == []


def test_cannot_invite_existing_member(client, team):
    ws_id, p = team
    r = invite(client, ws_id, p["admin"], p["member"].email)
    assert r.status_code == 409 and r.json()["detail"] == "Member Person is already a member."


@pytest.mark.parametrize("email", ["not-an-email", ""])
def test_invite_invalid_email(client, team, email):
    ws_id, p = team
    assert invite(client, ws_id, p["admin"], email).status_code == 422


def test_cannot_invite_as_owner(client, team):
    ws_id, p = team
    assert invite(client, ws_id, p["admin"], "new@acme-test.com", "owner").status_code == 422


# ---------- members ----------

@pytest.mark.parametrize("role", ["admin", "member", "viewer"])
def test_every_member_can_list_members(client, team, role):
    ws_id, p = team
    r = client.get(f"/api/workspaces/{ws_id}/members", headers=p[role].headers)
    assert r.status_code == 200
    assert {m["role"] for m in r.json()} == {"admin", "member", "viewer"}


def test_admin_changes_role_and_it_is_logged(client, team):
    ws_id, p = team
    r = client.patch(f"/api/workspaces/{ws_id}/members/{p['viewer'].id}", json={"role": "member"},
                     headers=p["admin"].headers)
    assert r.status_code == 200 and r.json()["role"] == "member"
    with SessionLocal() as db:
        log = db.scalar(select(ActivityLog).where(ActivityLog.entity_id == uuid.UUID(p["viewer"].id),
                                                  ActivityLog.action == "updated"))
    assert log.changes == {"role": {"old": "viewer", "new": "member"}}


@pytest.mark.parametrize("via", ["role change", "invite"])
def test_manager_can_be_added_and_can_list_members(client, person, team, via):
    ws_id, p = team
    if via == "invite":
        manager = person("Mona Manager")
        join(client, ws_id, p["admin"], manager, "manager")
    else:
        manager = p["member"]
        r = client.patch(f"/api/workspaces/{ws_id}/members/{manager.id}", json={"role": "manager"},
                         headers=p["admin"].headers)
        assert r.status_code == 200 and r.json()["role"] == "manager"
    r = client.get(f"/api/workspaces/{ws_id}/members", headers=manager.headers)
    assert r.status_code == 200
    assert {m["user_id"]: m["role"] for m in r.json()}[manager.id] == "manager"


def test_cannot_change_role_to_owner(client, team):
    ws_id, p = team
    url = f"/api/workspaces/{ws_id}/members/{p['member'].id}"
    assert client.patch(url, json={"role": "owner"}, headers=p["admin"].headers).status_code == 422
    with SessionLocal() as db:
        assert db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(p["member"].id))).role == "member"


def test_admin_removes_member(client, team):
    ws_id, p = team
    url = f"/api/workspaces/{ws_id}/members/{p['member'].id}"
    assert client.delete(url, headers=p["admin"].headers).status_code == 204
    assert client.get(f"/api/workspaces/{ws_id}", headers=p["member"].headers).status_code == 404


def test_last_admin_cannot_leave_or_be_demoted(client, team):
    ws_id, p = team
    url = f"/api/workspaces/{ws_id}/members/{p['admin'].id}"
    for r in (client.patch(url, json={"role": "member"}, headers=p["admin"].headers),
              client.delete(url, headers=p["admin"].headers)):
        assert r.status_code == 409
        assert r.json()["detail"] == "Add another admin first."
    with SessionLocal() as db:
        assert db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(p["admin"].id))).role == "admin"


def test_admin_can_step_down_when_another_admin_exists(client, team):
    ws_id, p = team
    h = p["admin"].headers
    client.patch(f"/api/workspaces/{ws_id}/members/{p['member'].id}", json={"role": "admin"}, headers=h)
    r = client.patch(f"/api/workspaces/{ws_id}/members/{p['admin'].id}", json={"role": "member"}, headers=h)
    assert r.status_code == 200 and r.json()["role"] == "member"
    assert client.get(f"/api/workspaces/{ws_id}", headers=h).json()["role"] == "member"


def test_unknown_member(client, team):
    ws_id, p = team
    url = f"/api/workspaces/{ws_id}/members/{uuid.uuid4()}"
    assert client.patch(url, json={"role": "member"}, headers=p["admin"].headers).status_code == 404


# ---------- role checks on every route ----------

def admin_only_calls(ws_id, target_id, inv_id):
    base = f"/api/workspaces/{ws_id}"
    return [
        ("PATCH", f"{base}/members/{target_id}", {"role": "viewer"}),
        ("DELETE", f"{base}/members/{target_id}", None),
        ("GET", f"{base}/invitations", None),
        ("POST", f"{base}/invitations", {"email": "new@acme-test.com", "role": "member"}),
        ("POST", f"{base}/invitations/{inv_id}/renew", None),
        ("DELETE", f"{base}/invitations/{inv_id}", None),
    ]


@pytest.mark.parametrize("role", ["manager", "member", "viewer"])
def test_non_admins_get_403_on_every_admin_route(client, person, team, role):
    ws_id, p = team
    if role == "manager":
        p["manager"] = person("Mona Manager")
        join(client, ws_id, p["admin"], p["manager"], "manager")
    inv_id = invite(client, ws_id, p["admin"], "pending@acme-test.com").json()["id"]
    for method, url, body in admin_only_calls(ws_id, p["member"].id, inv_id):
        r = client.request(method, url, json=body, headers=p[role].headers)
        assert r.status_code == 403, (method, url, r.status_code)


def test_outsiders_get_404_on_every_workspace_route(client, person, team):
    ws_id, p = team
    outsider = person("Outsider")
    inv_id = invite(client, ws_id, p["admin"], "pending@acme-test.com").json()["id"]
    calls = admin_only_calls(ws_id, p["member"].id, inv_id) + [("GET", f"/api/workspaces/{ws_id}/members", None)]
    for method, url, body in calls:
        r = client.request(method, url, json=body, headers=outsider.headers)
        assert r.status_code == 404, (method, url, r.status_code)


def test_every_team_route_requires_login(client, team):
    """Except the invite preview, which is public (see test_invite_preview_and_accept)."""
    ws_id, p = team
    inv = invite(client, ws_id, p["admin"], "pending@acme-test.com").json()
    calls = admin_only_calls(ws_id, p["member"].id, inv["id"]) + [
        ("GET", f"/api/workspaces/{ws_id}/members", None),
        ("POST", f"/api/invitations/{inv['token']}/accept", None),
    ]
    for method, url, body in calls:
        r = client.request(method, url, json=body)
        assert r.status_code == 401, (method, url, r.status_code)
