"""Which invites managers may handle, and invite changes at the same moment."""
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app.db.models import ActivityLog, Invitation, Membership, User
from app.db.session import SessionLocal
from app.team import service
from app.team.schemas import InviteIn
from tests.api_fixtures import Person, expire, invite, join, overlap, saved_state

# ---------- manager invites ----------

MANAGER_ROLES = ["member", "viewer"]  # invites a manager may handle
ADMIN_ONLY_ROLES = ["admin", "manager"]  # invites only an admin may handle
EXPIRY = pytest.mark.parametrize("expired", [False, True], ids=["open", "expired"])


def list_invites(client, ws_id, by: Person):
    r = client.get(f"/api/workspaces/{ws_id}/invitations", headers=by.headers)
    assert r.status_code == 200
    return {i["id"] for i in r.json()}


def make_invite(client, ws_id, by: Person, email, role, expired=False):
    r = invite(client, ws_id, by, email, role)
    assert r.status_code == 201
    if expired:
        expire(r.json()["id"])
    return r.json()


def open_roles(ws_id, email):
    """Roles of the pending invites for one email. There must never be more than one."""
    with SessionLocal() as db:
        return list(db.scalars(select(Invitation.role).where(
            Invitation.workspace_id == uuid.UUID(ws_id), Invitation.email == email,
            Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None))))


@EXPIRY
def test_manager_sees_only_member_and_viewer_invites(client, team, expired):
    ws_id, p = team
    ids = {role: make_invite(client, ws_id, p["admin"], f"{role}@acme-test.com", role, expired)["id"]
           for role in MANAGER_ROLES + ADMIN_ONLY_ROLES}
    assert list_invites(client, ws_id, p["manager"]) == {ids["member"], ids["viewer"]}
    assert list_invites(client, ws_id, p["admin"]) == set(ids.values())


@pytest.mark.parametrize("role", MANAGER_ROLES)
def test_manager_invite_can_be_accepted(client, person, team, role):
    ws_id, p = team
    ali = person("Ali")
    join(client, ws_id, p["manager"], ali, role)
    assert client.get(f"/api/workspaces/{ws_id}", headers=ali.headers).json()["role"] == role


@EXPIRY
@pytest.mark.parametrize("sender", ["admin", "manager"])
@pytest.mark.parametrize("role", MANAGER_ROLES)
def test_manager_renews_and_revokes_member_and_viewer_invites(client, team, role, sender, expired):
    ws_id, p = team
    h = p["manager"].headers
    first = make_invite(client, ws_id, p[sender], "new@acme-test.com", role, expired)
    renewed = client.post(f"/api/workspaces/{ws_id}/invitations/{first['id']}/renew", headers=h)
    assert renewed.status_code == 201 and renewed.json()["role"] == role
    assert client.get(f"/api/invitations/{first['token']}").json()["status"] == "revoked"
    assert client.get(f"/api/invitations/{renewed.json()['token']}").json()["status"] == "open"

    if expired:
        expire(renewed.json()["id"])
    url = f"/api/workspaces/{ws_id}/invitations/{renewed.json()['id']}"
    assert client.delete(url, headers=h).status_code == 204
    assert list_invites(client, ws_id, p["admin"]) == set()


@pytest.mark.parametrize("role", ADMIN_ONLY_ROLES)
def test_manager_cannot_create_admin_or_manager_invites(client, team, role):
    ws_id, p = team
    before = saved_state(ws_id)
    assert invite(client, ws_id, p["manager"], "new@acme-test.com", role).status_code == 403
    assert saved_state(ws_id) == before


@EXPIRY
@pytest.mark.parametrize("role", ADMIN_ONLY_ROLES)
def test_manager_cannot_renew_or_revoke_admin_or_manager_invites(client, team, role, expired):
    ws_id, p = team
    inv = make_invite(client, ws_id, p["admin"], "new@acme-test.com", role, expired)
    before = saved_state(ws_id)
    url = f"/api/workspaces/{ws_id}/invitations/{inv['id']}"
    assert client.post(f"{url}/renew", headers=p["manager"].headers).status_code == 403
    assert client.delete(url, headers=p["manager"].headers).status_code == 403
    assert saved_state(ws_id) == before


@EXPIRY
@pytest.mark.parametrize("new_role", MANAGER_ROLES)
@pytest.mark.parametrize("role", ADMIN_ONLY_ROLES)
def test_manager_cannot_replace_admin_or_manager_invites(client, team, role, new_role, expired):
    ws_id, p = team
    inv = make_invite(client, ws_id, p["admin"], "new@acme-test.com", role, expired)
    before = saved_state(ws_id)
    r = invite(client, ws_id, p["manager"], "NEW@acme-test.com", new_role)  # email case must not matter
    assert r.status_code == 409
    assert r.json()["detail"] == "This person already has an invite that only an admin can change."
    assert saved_state(ws_id) == before
    expected = "expired" if expired else "open"
    assert client.get(f"/api/invitations/{inv['token']}").json()["status"] == expected


@EXPIRY
@pytest.mark.parametrize(("by", "old_role", "new_role"), [
    ("manager", "member", "viewer"),
    ("manager", "viewer", "member"),
    *[("admin", role, "viewer") for role in MANAGER_ROLES + ADMIN_ONLY_ROLES],
])
def test_allowed_replacements(client, team, by, old_role, new_role, expired):
    ws_id, p = team
    old = make_invite(client, ws_id, p["admin"], "new@acme-test.com", old_role, expired)
    new = make_invite(client, ws_id, p[by], "new@acme-test.com", new_role)
    assert client.get(f"/api/invitations/{old['token']}").json()["status"] == "revoked"
    assert client.get(f"/api/invitations/{new['token']}").json()["status"] == "open"
    assert open_roles(ws_id, "new@acme-test.com") == [new_role]
    with SessionLocal() as db:  # the log shows who cancelled the old invite
        logs = db.scalars(select(ActivityLog).where(ActivityLog.entity_id == uuid.UUID(old["id"]),
                                                    ActivityLog.action == "deleted")).all()
    assert [(str(log.actor_id), log.changes) for log in logs] == [
        (p[by].id, {"reason": "replaced", "email": "new@acme-test.com"}),
    ]


def test_invite_from_another_workspace_is_not_found(client, team):
    """Even when the manager is an admin of that other workspace."""
    ws_id, p = team
    manager = p["manager"]
    other = client.post("/api/workspaces", json={"name": "Other", "slug": f"other-{uuid.uuid4().hex[:8]}"},
                        headers=manager.headers).json()["id"]
    inv = make_invite(client, other, manager, "new@acme-test.com", "member")
    before = saved_state(other)
    url = f"/api/workspaces/{ws_id}/invitations/{inv['id']}"
    assert client.post(f"{url}/renew", headers=manager.headers).status_code == 404
    assert client.delete(url, headers=manager.headers).status_code == 404
    assert saved_state(other) == before


# ---------- invites at once ----------

def create_in(db, ws_id, by: Person, email, role):
    """An admin's create, left uncommitted."""
    service.create_invitation(db, db.get(User, uuid.UUID(by.id)), uuid.UUID(ws_id),
                              InviteIn(email=email, role=role))


# The first create makes a viewer invite, the second a manager one, and the existing
# invite is for a member, so the open invite's role shows which request made it.
@pytest.mark.parametrize(("first", "second", "code", "open_after", "joined"), [
    ("create", "create", 409, ["viewer"], False),
    ("create", "renew", 404, ["viewer"], False),
    ("renew", "create", 409, ["member"], False),
    ("accept", "revoke", 404, [], True),
    ("revoke", "accept", 410, [], False),
    ("accept", "renew", 404, [], True),
    ("renew", "accept", 410, ["member"], False),
    ("accept", "create", 409, [], True),
    ("create", "accept", 410, ["viewer"], False),
])
def test_two_changes_to_one_invite_at_once(client, person, team, first, second, code, open_after, joined):
    ws_id, p = team
    admin, ali = p["admin"], person("Ali Raza")
    inv = make_invite(client, ws_id, admin, ali.email, "member")
    ws, inv_id = uuid.UUID(ws_id), uuid.UUID(inv["id"])
    url = f"/api/workspaces/{ws_id}/invitations/{inv['id']}"

    def run_first(db):
        actor = db.get(User, uuid.UUID(admin.id))
        match first:
            case "create":
                create_in(db, ws_id, admin, ali.email, "viewer")
            case "renew":
                service.renew_invitation(db, actor, ws, inv_id)
            case "revoke":
                service.revoke_invitation(db, actor, ws, inv_id)
            case "accept":
                service.accept(db, db.get(User, uuid.UUID(ali.id)), inv["token"])

    def send_second():
        match second:
            case "create":
                return invite(client, ws_id, admin, ali.email, "manager")
            case "renew":
                return client.post(f"{url}/renew", headers=admin.headers)
            case "revoke":
                return client.delete(url, headers=admin.headers)
            case "accept":
                return client.post(f"/api/invitations/{inv['token']}/accept", headers=ali.headers)

    r = overlap(run_first, send_second)
    assert r.status_code == code, r.text
    if (first, second) == ("accept", "create"):
        assert r.json()["detail"] == "Ali Raza is already a member."
    elif code == 409:
        assert r.json()["detail"] == "Someone else just invited this person. Reload and try again."
    assert open_roles(ws_id, ali.email) == open_after
    with SessionLocal() as db:
        old = db.get(Invitation, inv_id)
        assert (old.accepted_at is not None, old.revoked_at is not None) == (joined, not joined)
        assert (db.get(Membership, (ws, uuid.UUID(ali.id))) is not None) == joined


def test_two_first_invites_at_once(client, team):
    """No existing invite to lock, so the unique index makes the second one wait."""
    ws_id, p = team
    email = "new@acme-test.com"
    r = overlap(lambda db: create_in(db, ws_id, p["admin"], email, "viewer"),
                lambda: invite(client, ws_id, p["admin"], email, "member"))
    assert r.status_code == 409
    assert r.json()["detail"] == "Someone else just invited this person. Reload and try again."
    assert open_roles(ws_id, email) == ["viewer"]


@pytest.mark.parametrize("existing", [False, True], ids=["no invite yet", "replacing a member invite"])
@pytest.mark.parametrize("role", ADMIN_ONLY_ROLES)
def test_manager_never_revokes_an_invite_added_at_the_same_moment(client, team, role, existing):
    ws_id, p = team
    email = "new@acme-test.com"
    if existing:
        make_invite(client, ws_id, p["admin"], email, "member")
    r = overlap(lambda db: create_in(db, ws_id, p["admin"], email, role),
                lambda: invite(client, ws_id, p["manager"], email, "viewer"))
    assert r.status_code == 409
    assert open_roles(ws_id, email) == [role]


def test_failed_renew_keeps_the_old_invite(client, team, monkeypatch):
    """Renew holds a lock on the old invite, so a real request can't cause this conflict.
    Saving the new invite twice causes the same database error."""
    ws_id, p = team
    inv = make_invite(client, ws_id, p["admin"], "new@acme-test.com", "member")
    before = saved_state(ws_id)
    issue = service._issue

    def issue_twice(*args):
        issue(*args)
        return issue(*args)

    monkeypatch.setattr(service, "_issue", issue_twice)
    r = client.post(f"/api/workspaces/{ws_id}/invitations/{inv['id']}/renew", headers=p["admin"].headers)
    assert r.status_code == 409
    assert saved_state(ws_id) == before
    assert client.get(f"/api/invitations/{inv['token']}").json()["status"] == "open"


# Each test below keeps `loaded` in a variable: SQLAlchemy forgets objects nothing refers to,
# and then there would be no old values to test.

def test_locking_a_revoked_invite_returns_404(client, team):
    ws_id, p = team
    inv = make_invite(client, ws_id, p["admin"], "new@acme-test.com", "member")
    url = f"/api/workspaces/{ws_id}/invitations/{inv['id']}"
    with SessionLocal() as db:
        loaded = db.get(Invitation, uuid.UUID(inv["id"]))
        assert client.delete(url, headers=p["admin"].headers).status_code == 204
        assert loaded.revoked_at is None  # still the old value
        with pytest.raises(HTTPException) as e:
            service.revoke_invitation(db, db.get(User, uuid.UUID(p["admin"].id)),
                                      uuid.UUID(ws_id), loaded.id)
    assert e.value.status_code == 404


def test_locking_an_invite_reads_its_current_role(client, team):
    """The app never edits an invite's role. This proves the role check can't use old values."""
    ws_id, p = team
    inv_id = uuid.UUID(make_invite(client, ws_id, p["admin"], "new@acme-test.com", "member")["id"])
    with SessionLocal() as db, SessionLocal() as other:
        loaded = db.get(Invitation, inv_id)
        other.execute(update(Invitation).where(Invitation.id == inv_id).values(role="admin"))
        other.commit()
        assert loaded.role == "member"  # still the old value
        with pytest.raises(HTTPException) as e:
            service.revoke_invitation(db, db.get(User, uuid.UUID(p["manager"].id)),
                                      uuid.UUID(ws_id), inv_id)
    assert e.value.status_code == 403


def test_accepting_a_revoked_invite_returns_410(client, person, team):
    ws_id, p = team
    ali = person("Ali")
    inv = make_invite(client, ws_id, p["admin"], ali.email, "member")
    url = f"/api/workspaces/{ws_id}/invitations/{inv['id']}"
    with SessionLocal() as db:
        loaded = db.get(Invitation, uuid.UUID(inv["id"]))
        assert client.delete(url, headers=p["admin"].headers).status_code == 204
        assert loaded.revoked_at is None  # still the old value
        with pytest.raises(HTTPException) as e:
            service.accept(db, db.get(User, uuid.UUID(ali.id)), inv["token"])
    assert e.value.status_code == 410
