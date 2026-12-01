"""Nobody can finish a change with a role they've just lost, and membership locks never deadlock.

The first permission check reads the caller's role before any waiting. These tests change that
role after the check, while the request waits, so only the second check can catch it.
"""
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import func, select, update

from app.db.models import (
    ActivityLog,
    Holiday,
    Invitation,
    Membership,
    Project,
    ProjectManager,
    User,
    Workspace,
)
from app.db.session import SessionLocal
from app.projects import service as projects
from app.projects.deps import get_managed_project
from app.projects.schemas import ProjectCreate, ProjectUpdate
from app.team import service as team_service
from app.team.schemas import InviteIn
from app.workspaces import service as workspaces
from app.workspaces.schemas import HolidayIn, WorkspaceUpdate
from tests.api_fixtures import (
    Person,
    add_manager,
    change_member,
    invite,
    join,
    lock_member,
    make_project,
    overlap,
    project_body,
    project_url,
    race,
    role_sql,
    set_archived,
    set_role,
)

EMAIL = "new@acme-test.com"
NEW_HOLIDAY = {"date": "2027-01-01", "name": "New Year"}


@dataclass
class World:
    """A workspace where every write in WRITES can succeed."""

    ws_id: str
    people: dict[str, Person]
    project: str
    archived: str
    invite: str
    holiday: str


@pytest.fixture
def world(client, person, team):
    ws_id, p = team
    for name, role in (("boss", "admin"), ("spare", "manager")):
        p[name] = person(f"{name.title()} Person")
        join(client, ws_id, p["admin"], p[name], role)
    active, archived = (make_project(client, ws_id, p["admin"], key=key)["id"] for key in ("ACT", "OLD"))
    for project_id in (active, archived):
        add_manager(ws_id, project_id, p["manager"])
    set_archived(archived)
    pending = invite(client, ws_id, p["admin"], EMAIL, "viewer").json()["id"]
    holiday = client.post(f"/api/workspaces/{ws_id}/holidays", json={"date": "2026-12-25", "name": "Christmas"},
                          headers=p["admin"].headers).json()["id"]
    return World(ws_id, p, active, archived, pending, holiday)


# ---------- every write ----------

PROJECT_WRITES = ["edit project", "archive project", "restore project"]
ASSIGN_WRITES = ["assign", "unassign"]
INVITE_WRITES = ["create invite", "renew invite", "revoke invite"]
OTHER_WRITES = ["create project", "change role", "remove member", "edit settings", "add holiday", "delete holiday"]

# Writes that lock a project or invite before the caller's membership.
LOCKING_CASES = [*[("admin", w) for w in PROJECT_WRITES + ASSIGN_WRITES + INVITE_WRITES],
                 *[("manager", w) for w in PROJECT_WRITES + INVITE_WRITES]]
ALL_CASES = [*LOCKING_CASES, *[("admin", w) for w in OTHER_WRITES]]


def send(client, w: World, write, by: Person, invite_role="member"):
    """Make the change through the API."""
    base = f"/api/workspaces/{w.ws_id}"
    project = project_url(w.ws_id, w.project)
    p = w.people
    method, url, body = {
        "create project": ("POST", project_url(w.ws_id), project_body(key="NEW")),
        "edit project": ("PATCH", project, {"version": 1, "name": "Changed"}),
        "archive project": ("POST", f"{project}/archive", None),
        "restore project": ("POST", f"{project_url(w.ws_id, w.archived)}/restore", None),
        "assign": ("PUT", f"{project}/managers/{p['spare'].id}", None),
        "unassign": ("DELETE", f"{project}/managers/{p['manager'].id}", None),
        "create invite": ("POST", f"{base}/invitations", {"email": EMAIL, "role": invite_role}),
        "renew invite": ("POST", f"{base}/invitations/{w.invite}/renew", None),
        "revoke invite": ("DELETE", f"{base}/invitations/{w.invite}", None),
        "change role": ("PATCH", f"{base}/members/{p['member'].id}", {"role": "viewer"}),
        "remove member": ("DELETE", f"{base}/members/{p['viewer'].id}", None),
        "edit settings": ("PATCH", base, {"name": "Renamed"}),
        "add holiday": ("POST", f"{base}/holidays", NEW_HOLIDAY),
        "delete holiday": ("DELETE", f"{base}/holidays/{w.holiday}", None),
    }[write]
    return client.request(method, url, json=body, headers=by.headers)


def run_in(db, w: World, write, by: Person):
    """Make the same change as `send()`, but don't commit it."""
    ws, actor, p = uuid.UUID(w.ws_id), db.get(User, uuid.UUID(by.id)), w.people
    project_id, invite_id = uuid.UUID(w.project), uuid.UUID(w.invite)

    def managed(target):
        return get_managed_project(uuid.UUID(target), db.get(Membership, (ws, actor.id)), db)

    match write:
        case "create project":
            projects.create_project(db, actor, ws, ProjectCreate(**project_body(key="NEW")))
        case "edit project":
            projects.update_project(db, actor, managed(w.project), ProjectUpdate(version=1, name="Changed"))
        case "archive project":
            projects.archive_project(db, actor, managed(w.project))
        case "restore project":
            projects.restore_project(db, actor, managed(w.archived))
        case "assign":
            projects.assign_manager(db, actor, ws, project_id, uuid.UUID(p["spare"].id))
        case "unassign":
            projects.unassign_manager(db, actor, ws, project_id, uuid.UUID(p["manager"].id))
        case "create invite":
            team_service.create_invitation(db, actor, ws, InviteIn(email=EMAIL, role="member"))
        case "renew invite":
            team_service.renew_invitation(db, actor, ws, invite_id)
        case "revoke invite":
            team_service.revoke_invitation(db, actor, ws, invite_id)
        case "change role":
            team_service.change_role(db, actor, ws, uuid.UUID(p["member"].id), "viewer")
        case "remove member":
            team_service.remove_member(db, actor, ws, uuid.UUID(p["viewer"].id))
        case "edit settings":
            workspaces.update(db, actor, ws, WorkspaceUpdate(name="Renamed"))
        case "add holiday":
            workspaces.add_holiday(db, actor, ws, HolidayIn(**NEW_HOLIDAY))
        case "delete holiday":
            workspaces.delete_holiday(db, actor, ws, uuid.UUID(w.holiday))
        case _:
            raise AssertionError(write)


def lock_target(db, w: World, write):
    """Hold the project or invite that this write locks first."""
    if write in INVITE_WRITES:
        db.execute(select(Invitation.id).where(Invitation.id == uuid.UUID(w.invite)).with_for_update())
    else:
        project_id = w.archived if write == "restore project" else w.project
        projects.get_project(db, uuid.UUID(w.ws_id), uuid.UUID(project_id), lock=True)


def saved_except(ws_id, p: Person):
    """Everything saved in the workspace, except this person's own membership and assignments."""
    rows = []
    with SessionLocal() as db:
        for model in (Workspace, Membership, Invitation, Holiday, Project, ProjectManager, ActivityLog):
            table = model.__table__
            query = select(table).where((table.c.id if model is Workspace else table.c.workspace_id) == uuid.UUID(ws_id))
            if model in (Membership, ProjectManager):
                query = query.where(table.c.user_id != uuid.UUID(p.id))
            rows += [(table.name, repr(tuple(row))) for row in db.execute(query)]
    return sorted(rows)


def logged_by(ws_id, p: Person):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(ActivityLog).where(
            ActivityLog.workspace_id == uuid.UUID(ws_id), ActivityLog.actor_id == uuid.UUID(p.id)))


def check_refused(client, w: World, caller, write, race_with):
    """`race_with(request, by, role)` sends the request while the caller's role changes."""
    by = w.people[caller]
    for role, code in (("viewer", 403), (None, 404)):  # demoted, then removed
        before = saved_except(w.ws_id, by)
        r = race_with(lambda: send(client, w, write, by), by, role)
        assert r.status_code == code, (role, r.text)
        assert saved_except(w.ws_id, by) == before, role
        if role is not None:
            set_role(w.ws_id, by, caller)  # back to their first role (each key in `people` used here is also the role)


# ---------- the caller loses their role ----------

@pytest.mark.parametrize(("caller", "write"), ALL_CASES)
def test_role_change_already_in_progress(client, world, caller, write):
    """The request waits for the role change, then is refused."""
    check_refused(client, world, caller, write, lambda request, by, role: overlap(
        lambda db: db.execute(role_sql(world.ws_id, by, role)), request))


@pytest.mark.parametrize(("caller", "write"), LOCKING_CASES)
def test_role_changes_while_waiting_for_a_project_or_invite(client, world, caller, write):
    """The waiting request must not hold the caller's membership yet, or their role couldn't change."""
    check_refused(client, world, caller, write, lambda request, by, role: overlap(
        lambda db: lock_target(db, world, write), request, lambda: set_role(world.ws_id, by, role)))


@pytest.mark.parametrize(("caller", "write", "role"), [
    *[(caller, write, "viewer") for caller, write in ALL_CASES],
    # A removal takes the same lock, so one of each kind of write is enough.
    *[("admin", write, None) for write in ("edit project", "assign", "create invite", "change role", "edit settings")],
    ("manager", "edit project", None),
])
def test_role_change_waits_for_a_request_that_started_first(client, world, caller, write, role):
    by, boss = world.people[caller], world.people["boss"]
    before = logged_by(world.ws_id, by)
    r = overlap(lambda db: run_in(db, world, write, by),
                lambda: change_member(client, world.ws_id, boss, by, role))
    assert r.status_code == (204 if role is None else 200), r.text
    assert logged_by(world.ws_id, by) > before  # the request finished
    with SessionLocal() as db:
        membership = db.get(Membership, (uuid.UUID(world.ws_id), uuid.UUID(by.id)))
        assert (membership and membership.role) == role


# ---------- an admin becomes a manager ----------

@pytest.mark.parametrize(("write", "old_role", "new_role", "code"), [
    *[(write, old, "member", code) for old in ("member", "viewer")
      for write, code in (("create invite", 201), ("renew invite", 201), ("revoke invite", 204))],
    *[(write, old, "member", code) for old in ("admin", "manager")
      for write, code in (("create invite", 409), ("renew invite", 403), ("revoke invite", 403))],
    *[("create invite", "member", new, 403) for new in ("admin", "manager")],
])
def test_admin_becomes_a_manager_while_waiting_for_an_invite(client, world, write, old_role, new_role, code):
    """From then on, they can only do what a manager can."""
    admin = world.people["admin"]
    with SessionLocal() as db:
        db.execute(update(Invitation).where(Invitation.id == uuid.UUID(world.invite)).values(role=old_role))
        db.commit()
    before = saved_except(world.ws_id, admin)
    r = overlap(lambda db: lock_target(db, world, write),
                lambda: send(client, world, write, admin, new_role),
                lambda: set_role(world.ws_id, admin, "manager"))
    assert r.status_code == code, r.text
    if code == 409:
        assert r.json()["detail"] == "This person already has an invite that only an admin can change."
    assert (saved_except(world.ws_id, admin) == before) == (code in (403, 409))


@pytest.mark.parametrize("assigned", [False, True], ids=["unassigned", "assigned"])
@pytest.mark.parametrize("write", PROJECT_WRITES + ASSIGN_WRITES)
def test_admin_becomes_a_manager_while_waiting_for_a_project(client, world, write, assigned):
    """They can only edit, archive or restore it if they're assigned, and can't assign anyone."""
    admin = world.people["admin"]

    def become_manager():
        set_role(world.ws_id, admin, "manager")
        if assigned:
            for project_id in (world.project, world.archived):
                add_manager(world.ws_id, project_id, admin)

    before = saved_except(world.ws_id, admin)
    r = overlap(lambda db: lock_target(db, world, write), lambda: send(client, world, write, admin), become_manager)
    if write in PROJECT_WRITES and assigned:
        assert r.status_code == 200, r.text
        assert saved_except(world.ws_id, admin) != before
    else:
        assert r.status_code == 403, r.text
        if write in PROJECT_WRITES:
            assert r.json()["detail"] == "You can only manage projects assigned to you"
        assert saved_except(world.ws_id, admin) == before


# ---------- two changes to members at once ----------

ACT = {"demote": "member", "remove": None}


def member_logs(ws_id, p: Person):
    with SessionLocal() as db:
        logs = db.scalars(select(ActivityLog).where(
            ActivityLog.workspace_id == uuid.UUID(ws_id), ActivityLog.entity_type == "membership",
            ActivityLog.entity_id == uuid.UUID(p.id), ActivityLog.action != "created").order_by(ActivityLog.id))
        return [(log.action, log.changes["role"]) for log in logs]


def admins(ws_id):
    with SessionLocal() as db:
        return {str(i) for i in db.scalars(select(Membership.user_id).where(
            Membership.workspace_id == uuid.UUID(ws_id), Membership.role == "admin"))}


def change_member_in(db, ws_id, by: Person, target: Person, role):
    """The same change as `change_member()`, but not committed."""
    args = db, db.get(User, uuid.UUID(by.id)), uuid.UUID(ws_id), uuid.UUID(target.id)
    if role is None:
        team_service.remove_member(*args)
    else:
        team_service.change_role(*args, role)


@pytest.mark.parametrize("first_admin", ["lower id", "higher id"])
@pytest.mark.parametrize("second", ["viewer", None], ids=["change role", "remove"])
def test_member_is_removed_first(client, team, two_admins, second, first_admin):
    ws_id, low, high = two_admins
    target = team[1]["member"]
    a, b = (low, high) if first_admin == "lower id" else (high, low)
    r = overlap(lambda db: change_member_in(db, ws_id, a, target, None),
                lambda: change_member(client, ws_id, b, target, second))
    assert r.status_code == 404 and r.json()["detail"] == "Member not found"
    assert member_logs(ws_id, target) == [("deleted", "member")]


@pytest.mark.parametrize("first_admin", ["lower id", "higher id"])
def test_member_role_changes_first(client, team, two_admins, first_admin):
    """The second change uses and logs the new role."""
    ws_id, low, high = two_admins
    target = team[1]["member"]
    a, b = (low, high) if first_admin == "lower id" else (high, low)
    r = overlap(lambda db: change_member_in(db, ws_id, a, target, "manager"),
                lambda: change_member(client, ws_id, b, target, "viewer"))
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    r = overlap(lambda db: change_member_in(db, ws_id, b, target, "manager"),
                lambda: change_member(client, ws_id, a, target, None))
    assert r.status_code == 204
    assert member_logs(ws_id, target) == [
        ("updated", {"old": "member", "new": "manager"}), ("updated", {"old": "manager", "new": "viewer"}),
        ("updated", {"old": "viewer", "new": "manager"}), ("deleted", "manager"),
    ]


@pytest.mark.parametrize("held", ["lower id", "higher id"])
@pytest.mark.parametrize("sent_first", ["lower id", "higher id"])
@pytest.mark.parametrize("high_act", ACT)
@pytest.mark.parametrize("low_act", ACT)
def test_two_admins_change_each_other(client, two_admins, low_act, high_act, sent_first, held):
    """Only one succeeds, whichever memberships they wait for and whoever goes first."""
    ws_id, low, high = two_admins
    calls = [(low, high, low_act), (high, low, high_act)]
    if sent_first == "higher id":
        calls.reverse()
    held_member = low if held == "lower id" else high
    responses = race(lambda db: lock_member(db, ws_id, held_member),
                     [lambda by=by, target=target, act=act: change_member(client, ws_id, by, target, ACT[act])
                      for by, target, act in calls])
    results = [(r.status_code, by, act) for r, (by, _, act) in zip(responses, calls, strict=True)]
    [(_, winner, act)] = [x for x in results if x[0] in (200, 204)]
    [(code, _, _)] = [x for x in results if x[0] not in (200, 204)]
    assert code == (403 if act == "demote" else 404)
    assert admins(ws_id) == {winner.id}
    assert member_logs(ws_id, winner) == []


@pytest.mark.parametrize("first_admin", ["lower id", "higher id"])
@pytest.mark.parametrize("second_act", ACT)
@pytest.mark.parametrize("first_act", ACT)
def test_the_only_two_admins_both_step_down(client, two_admins, first_act, second_act, first_admin):
    ws_id, low, high = two_admins
    a, b = (low, high) if first_admin == "lower id" else (high, low)
    r = overlap(lambda db: change_member_in(db, ws_id, a, a, ACT[first_act]),
                lambda: change_member(client, ws_id, b, b, ACT[second_act]))
    assert r.status_code == 409 and r.json()["detail"] == "Add another admin first."
    assert admins(ws_id) == {b.id}
    assert len(member_logs(ws_id, a)) == 1 and member_logs(ws_id, b) == []


# ---------- lock_memberships ----------

@pytest.mark.parametrize("for_change", [False, True])
def test_locking_memberships_reads_current_roles(client, team, for_change):
    ws_id, p = team
    ws = uuid.UUID(ws_id)
    ids = {name: uuid.UUID(x.id) for name, x in p.items()}
    with SessionLocal() as db:
        # Keep `loaded` in a variable: SQLAlchemy forgets objects nothing refers to.
        loaded = {name: db.get(Membership, (ws, user_id)) for name, user_id in ids.items()}
        assert change_member(client, ws_id, p["admin"], p["manager"], "viewer").status_code == 200
        assert change_member(client, ws_id, p["admin"], p["member"], None).status_code == 204
        assert (loaded["manager"].role, loaded["member"].role) == ("manager", "member")  # still the old values
        locked = workspaces.lock_memberships(
            db, ws, [ids["manager"], ids["member"], ids["manager"], uuid.uuid4()], for_change=for_change)
        assert {user_id: m.role for user_id, m in locked.items()} == {ids["manager"]: "viewer"}
