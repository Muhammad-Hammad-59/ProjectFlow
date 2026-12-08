"""Adding people to a project, changing their project roles, removing them, and changes at the
same moment. What happens to their tasks is in test_remove_access.py."""
import uuid

import pytest
from sqlalchemy import delete

from app.db.models import Membership, ProjectMember, User
from app.db.session import SessionLocal
from app.projects import service
from tests.api_fixtures import (
    Person,
    add_person,
    change_member,
    get_project,
    hold_project,
    invite,
    join,
    list_projects,
    lock_member,
    make_project,
    make_workspace,
    overlap,
    person_url,
    project_logs,
    project_url,
    race,
    remove_person,
    role_changes,
    saved_project,
    saved_roles,
    set_archived,
    set_person,
    set_project,
    set_role,
)

READ_ONLY = "Restore this project before changing it."
NOT_FOUND = "Project not found"
NOT_ASSIGNED = "This person is not assigned to the project"
ADMINS_ONLY = "Only admins can add, change or remove project managers"
IS_ADMIN = "Admins already have access to every project."
VIEWER_ONLY = "Workspace viewers can only be viewers in projects."
CANT_MANAGE = "Only admins and this project's managers can do this"
VIEWER = "Viewers can't make changes"
ARCHIVED = pytest.mark.parametrize("archived", [False, True], ids=["active", "archived"])
PROJECT_ROLES = ("manager", "member", "viewer")


@pytest.fixture
def project(client, team):
    ws_id, p = team
    return make_project(client, ws_id, p["admin"])


def edit(client, ws_id, project_id, by: Person, **body):
    return client.patch(project_url(ws_id, project_id), json=body, headers=by.headers)


def change(client, ws_id, project_id, by: Person, user_id, role):
    """Set their project role, or remove them if `role` is None."""
    if role is None:
        return remove_person(client, ws_id, project_id, by, user_id)
    return set_person(client, ws_id, project_id, by, user_id, role)


def put_role(ws_id, project_id, p: Person, role):
    """Set their saved role directly, or delete it if `role` is None. Nothing is logged."""
    with SessionLocal() as db:
        db.execute(delete(ProjectMember).where(ProjectMember.project_id == uuid.UUID(project_id),
                                               ProjectMember.user_id == uuid.UUID(p.id)))
        db.commit()
    if role:
        add_person(ws_id, project_id, p, role)


def state(project_id):
    return saved_project(project_id), saved_roles(project_id)


# ---------- add, change and remove ----------

def test_add_change_and_remove_several_people(client, person, team, project):
    ws_id, p = team
    admin, project_id = p["admin"], project["id"]
    amna, zara = person("Amna Ali"), person("Zara Zia")
    join(client, ws_id, admin, zara, "manager")
    join(client, ws_id, admin, amna, "member")  # a workspace member can manage a project
    row_before = saved_project(project_id)[0]

    def shown(someone, name, role):
        return {"user_id": someone.id, "full_name": name, "role": role}

    assert edit(client, ws_id, project_id, zara, version=1).status_code == 404
    r = set_person(client, ws_id, project_id, admin, zara.id, "viewer")
    assert r.status_code == 200 and r.json() == project | {"people": [shown(zara, "Zara Zia", "viewer")]}
    assert edit(client, ws_id, project_id, zara, version=1).status_code == 403

    r = set_person(client, ws_id, project_id, admin, amna.id, "manager")
    assert r.status_code == 200 and r.json()["people"] == [
        shown(amna, "Amna Ali", "manager"), shown(zara, "Zara Zia", "viewer")]
    assert get_project(client, ws_id, project_id, admin) == r.json()  # it was committed
    assert edit(client, ws_id, project_id, amna, version=1).status_code == 200

    # Amna manages the project, so the response is about her role.
    r = set_person(client, ws_id, project_id, amna, zara.id, "member")
    assert r.status_code == 200 and (r.json()["my_role"], r.json()["can_manage"]) == ("manager", True)
    r = remove_person(client, ws_id, project_id, amna, zara.id)
    assert r.status_code == 204 and r.content == b""
    assert list_projects(client, ws_id, zara) == []
    assert get_project(client, ws_id, project_id, amna)["people"] == [shown(amna, "Amna Ali", "manager")]

    assert role_changes(project_id) == [
        (admin.id, zara.id, None, "viewer"), (admin.id, amna.id, None, "manager"),
        (amna.id, zara.id, "viewer", "member"), (amna.id, zara.id, "member", None),
    ]
    logs = [log for log in project_logs(project_id) if "person" in log.changes]
    assert len({log.request_id for log in logs}) == 4  # one for each change
    assert all(str(log.workspace_id) == ws_id for log in logs)
    assert saved_project(project_id)[0] == row_before  # not even the version


def test_changing_people_does_not_make_an_open_edit_form_old(client, team, project):
    ws_id, p = team
    assert set_person(client, ws_id, project["id"], p["admin"], p["manager"].id, "manager").status_code == 200
    r = edit(client, ws_id, project["id"], p["manager"], version=project["version"], name="Saved")
    assert r.status_code == 200 and r.json()["name"] == "Saved"


@pytest.mark.parametrize("role", PROJECT_ROLES)
def test_repeats(client, team, project, role):
    """Setting the same role changes nothing. Removing someone again is a 404."""
    ws_id, p = team
    args = client, ws_id, project["id"], p["admin"], p["member"].id
    first = set_person(*args, role)
    before = state(project["id"])
    again = set_person(*args, role)
    assert again.status_code == 200 and again.json() == first.json()
    assert state(project["id"]) == before

    assert remove_person(*args).status_code == 204
    before = state(project["id"])
    r = remove_person(*args)
    assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert state(project["id"]) == before


@pytest.mark.parametrize("body", [
    None, {}, {"role": None}, {"role": "admin"}, {"role": "owner"}, {"role": ""}, {"role": 1},
    {"role": "member", "extra": 1},
])
def test_invalid_input(client, team, project, body):
    ws_id, p = team
    before = state(project["id"])
    url = person_url(ws_id, project["id"], p["member"].id)
    assert client.put(url, json=body, headers=p["admin"].headers).status_code == 422
    assert state(project["id"]) == before


def test_badly_formed_ids(client, team, project):
    ws_id, p = team
    for role in ("member", None):
        assert change(client, ws_id, "nope", p["admin"], p["member"].id, role).status_code == 422
        assert change(client, ws_id, project["id"], p["admin"], "nope", role).status_code == 422


# ---------- who may change whom ----------

@pytest.mark.parametrize("caller", ["admin", "manager", "member"])
def test_project_managers_cannot_touch_the_manager_role(client, person, team, project, caller):
    """Every current and requested role. The callers are an admin, and a project manager who
    is either a workspace manager or a workspace member."""
    ws_id, p = team
    project_id, by, target = project["id"], p[caller], person("Target Person")
    join(client, ws_id, p["admin"], target, "member")
    if caller != "admin":
        add_person(ws_id, project_id, by)
    for current in (None, *PROJECT_ROLES):
        for requested in (None, *PROJECT_ROLES):
            put_role(ws_id, project_id, target, current)
            before = state(project_id)
            r = change(client, ws_id, project_id, by, target.id, requested)
            case = current, requested, r.text
            if current is None and requested is None:
                assert r.status_code == 404, case
                assert r.json()["detail"] == NOT_ASSIGNED, case
            elif caller != "admin" and "manager" in (current, requested):
                assert r.status_code == 403, case
                assert r.json()["detail"] == ADMINS_ONLY, case
            else:
                assert r.status_code == (204 if requested is None else 200), case
                assert saved_roles(project_id).get((project_id, target.id)) == requested, case
                continue
            assert state(project_id) == before, case


@pytest.mark.parametrize("role", [*PROJECT_ROLES, None])
@pytest.mark.parametrize("caller", ["manager", "member"])
def test_project_managers_cannot_change_themselves(client, team, project, caller, role):
    ws_id, p = team
    add_person(ws_id, project["id"], p[caller])
    before = state(project["id"])
    r = change(client, ws_id, project["id"], p[caller], p[caller].id, role)
    assert r.status_code == 403 and r.json()["detail"] == ADMINS_ONLY
    assert state(project["id"]) == before


@ARCHIVED
def test_everyone_else_is_refused(client, person, team, project, archived):
    """In the order the checks run. Being a workspace manager doesn't help."""
    ws_id, p = team
    outsider, lost = person("Outsider"), person("Unassigned Manager")
    make_workspace(client, outsider)
    join(client, ws_id, p["admin"], lost, "manager")
    add_person(ws_id, project["id"], p["manager"], "member")
    add_person(ws_id, project["id"], p["member"], "viewer")
    add_person(ws_id, project["id"], p["viewer"], "viewer")
    if archived:
        set_archived(project["id"])
    before = state(project["id"])
    for by, code, detail in ((outsider, 404, "Workspace not found"), (lost, 404, NOT_FOUND),
                             (p["manager"], 403, CANT_MANAGE), (p["member"], 403, CANT_MANAGE),
                             (p["viewer"], 403, VIEWER)):
        for role in ("member", "manager", None):
            for user_id in (p["viewer"].id, by.id, uuid.uuid4()):
                r = change(client, ws_id, project["id"], by, user_id, role)
                assert (r.status_code, r.json()["detail"]) == (code, detail)
    url = person_url(ws_id, project["id"], p["viewer"].id)
    assert client.put(url, json={"role": "member"}).status_code == 401
    assert client.delete(url).status_code == 401
    assert state(project["id"]) == before


def test_managing_a_project_does_not_allow_invites(client, team, project):
    ws_id, p = team
    add_person(ws_id, project["id"], p["member"])
    assert set_person(client, ws_id, project["id"], p["member"], p["viewer"].id, "viewer").status_code == 200
    r = invite(client, ws_id, p["member"], "new@acme-test.com")
    assert r.status_code == 403
    # A workspace manager can invite people, but that gives no access to the project.
    assert invite(client, ws_id, p["manager"], "new@acme-test.com").status_code == 201
    r = set_person(client, ws_id, project["id"], p["manager"], p["viewer"].id, "viewer")
    assert r.status_code == 404 and r.json()["detail"] == NOT_FOUND


# ---------- who can have which role ----------

@pytest.mark.parametrize("role", PROJECT_ROLES)
def test_admins_cannot_have_a_project_role(client, team, two_admins, project, role):
    ws_id, admin, other = two_admins
    before = state(project["id"])
    for user_id in (admin.id, other.id):
        r = set_person(client, ws_id, project["id"], admin, user_id, role)
        assert r.status_code == 409 and r.json()["detail"] == IS_ADMIN
        r = remove_person(client, ws_id, project["id"], admin, user_id)
        assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert state(project["id"]) == before


@pytest.mark.parametrize("caller", ["admin", "manager"])
def test_workspace_viewers_can_only_be_viewers(client, team, project, caller):
    ws_id, p = team
    project_id = project["id"]
    add_person(ws_id, project_id, p["manager"])
    before = state(project_id)
    r = set_person(client, ws_id, project_id, p[caller], p["viewer"].id, "member")
    assert r.status_code == 409 and r.json()["detail"] == VIEWER_ONLY
    r = set_person(client, ws_id, project_id, p[caller], p["viewer"].id, "manager")
    assert (r.status_code, r.json()["detail"]) == (
        (409, VIEWER_ONLY) if caller == "admin" else (403, ADMINS_ONLY))  # this check runs first
    assert state(project_id) == before
    assert set_person(client, ws_id, project_id, p[caller], p["viewer"].id, "viewer").status_code == 200
    assert saved_roles(project_id)[project_id, p["viewer"].id] == "viewer"


@pytest.mark.parametrize("new", ["viewer", None])
@pytest.mark.parametrize("saved", ["manager", "member"])
def test_leftover_role_of_a_workspace_viewer(client, team, project, saved, new):
    """They count as a viewer, so a project manager can correct or remove it. The log has the saved role."""
    ws_id, p = team
    project_id, lead, target = project["id"], p["member"], p["manager"]
    add_person(ws_id, project_id, lead)
    add_person(ws_id, project_id, target, saved)
    set_role(ws_id, target, "viewer")
    r = change(client, ws_id, project_id, lead, target.id, new)
    assert r.status_code == (200 if new else 204), r.text
    assert saved_roles(project_id).get((project_id, target.id)) == new
    assert role_changes(project_id) == [(lead.id, target.id, saved, new)]


def test_leftover_role_of_an_admin_cannot_be_changed(client, team, project):
    ws_id, p = team
    add_person(ws_id, project["id"], p["manager"], "member")
    set_role(ws_id, p["manager"], "admin")
    before = state(project["id"])
    r = set_person(client, ws_id, project["id"], p["admin"], p["manager"].id, "member")
    assert r.status_code == 409 and r.json()["detail"] == IS_ADMIN
    r = remove_person(client, ws_id, project["id"], p["admin"], p["manager"].id)
    assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert state(project["id"]) == before


@pytest.mark.parametrize("caller", ["admin", "manager"])
def test_people_outside_the_workspace_are_not_found(client, person, team, project, caller):
    ws_id, p = team
    outsider = person("Outsider")
    make_workspace(client, outsider)
    add_person(ws_id, project["id"], p["manager"])
    before = state(project["id"])
    for user_id in (uuid.uuid4(), outsider.id):
        for role in PROJECT_ROLES:  # this check runs before the manager role check
            r = set_person(client, ws_id, project["id"], p[caller], user_id, role)
            assert r.status_code == 404 and r.json()["detail"] == "Member not found"
        r = remove_person(client, ws_id, project["id"], p[caller], user_id)
        assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert state(project["id"]) == before


@pytest.mark.parametrize("caller", ["admin", "manager"])
def test_archived_project_people_cannot_change_until_restored(client, team, project, caller):
    """Always the same error, even for a repeat or someone who can't be added."""
    ws_id, p = team
    project_id, by = project["id"], p[caller]
    add_person(ws_id, project_id, p["manager"])
    add_person(ws_id, project_id, p["member"], "member")
    set_archived(project_id)
    before = state(project_id)
    for user_id in (p["manager"].id, p["member"].id, p["admin"].id, p["viewer"].id, uuid.uuid4()):
        for role in (*PROJECT_ROLES, None):
            r = change(client, ws_id, project_id, by, user_id, role)
            assert r.status_code == 409 and r.json()["detail"] == READ_ONLY
    assert state(project_id) == before
    assert client.post(f"{project_url(ws_id, project_id)}/restore", headers=by.headers).status_code == 200
    assert set_person(client, ws_id, project_id, by, p["member"].id, "viewer").status_code == 200


def test_unknown_template_and_other_workspace_projects_are_not_found(client, team, project):
    """Even for an admin of both workspaces."""
    ws_id, p = team
    admin, target = p["admin"], p["member"]
    other = make_workspace(client, admin)
    theirs = make_project(client, other, admin)["id"]
    join(client, other, admin, target, "member")
    add_person(other, theirs, target, "member")
    add_person(ws_id, project["id"], target, "member")
    set_project(project["id"], is_template=True)
    before = state(theirs), state(project["id"])
    for project_id in (uuid.uuid4(), theirs, project["id"]):
        for role in ("viewer", None):
            r = change(client, ws_id, project_id, admin, target.id, role)
            assert r.status_code == 404 and r.json()["detail"] == NOT_FOUND
    assert (state(theirs), state(project["id"])) == before


# ---------- changes at the same moment ----------

def change_in(db, ws_id, project_id, by: Person, target: Person, role):
    """The same change as `change()`, but not committed."""
    actor = db.get(User, uuid.UUID(by.id))
    args = db, actor, db.get(Membership, (uuid.UUID(ws_id), actor.id)), uuid.UUID(project_id), uuid.UUID(target.id)
    if role is None:
        service.remove_person(*args)
    else:
        service.set_person_role(*args, role)


@pytest.mark.parametrize(("start", "first", "second", "code", "logged"), [
    (None, "member", "member", 200, [(None, "member")]),
    (None, "member", "manager", 200, [(None, "member"), ("member", "manager")]),
    ("member", "viewer", "manager", 200, [("member", "viewer"), ("viewer", "manager")]),
    ("member", None, None, 404, [("member", None)]),
    ("member", None, "viewer", 200, [("member", None), (None, "viewer")]),
    ("member", "manager", None, 204, [("member", "manager"), ("manager", None)]),
])
def test_two_admins_change_the_same_person(client, team, two_admins, project, start, first, second, code, logged):
    """The second change waits, then uses and logs what the first one saved."""
    ws_id, a, b = two_admins
    target, project_id = team[1]["member"], project["id"]
    put_role(ws_id, project_id, target, start)
    r = overlap(lambda db: change_in(db, ws_id, project_id, a, target, first),
                lambda: change(client, ws_id, project_id, b, target.id, second))
    assert r.status_code == code, r.text
    assert role_changes(project_id) == [
        (by.id, target.id, old, new) for by, (old, new) in zip((a, b), logged, strict=False)]
    assert saved_roles(project_id).get((project_id, target.id)) == logged[-1][1]


@pytest.mark.parametrize("second", ["viewer", None])
def test_someone_becomes_a_manager_first(client, team, project, second):
    """A project manager's change waits, and can't touch the new manager."""
    ws_id, p = team
    project_id, lead, target = project["id"], p["manager"], p["member"]
    add_person(ws_id, project_id, lead)
    add_person(ws_id, project_id, target, "member")
    r = overlap(lambda db: change_in(db, ws_id, project_id, p["admin"], target, "manager"),
                lambda: change(client, ws_id, project_id, lead, target.id, second))
    assert r.status_code == 403 and r.json()["detail"] == ADMINS_ONLY
    assert saved_roles(project_id)[project_id, target.id] == "manager"


@pytest.mark.parametrize("role", ["viewer", None])
def test_project_is_archived_first(client, team, project, role):
    ws_id, p = team
    add_person(ws_id, project["id"], p["member"], "member")
    before = saved_roles(project["id"])

    def archive(db):
        service.archive_project(db, db.get(User, uuid.UUID(p["admin"].id)), hold_project(db, project["id"]))

    r = overlap(archive, lambda: change(client, ws_id, project["id"], p["admin"], p["member"].id, role))
    assert r.status_code == 409 and r.json()["detail"] == READ_ONLY
    assert saved_roles(project["id"]) == before and role_changes(project["id"]) == []


@pytest.mark.parametrize("held", ["lower id", "higher id"])
@pytest.mark.parametrize("sent_first", ["add", "demote"])
@pytest.mark.parametrize("caller", ["lower id", "higher id"])
def test_admin_adds_someone_who_is_demoting_them(client, two_admins, caller, sent_first, held):
    """Both requests need both memberships. They must lock them in the same order."""
    ws_id, low, high = two_admins
    adder, demoter = (low, high) if caller == "lower id" else (high, low)
    project_id = make_project(client, ws_id, low)["id"]
    requests = {"add": lambda: set_person(client, ws_id, project_id, adder, demoter.id, "member"),
                "demote": lambda: change_member(client, ws_id, demoter, adder, "member")}
    order = sorted(requests, key=lambda name: name != sent_first)
    held_member = low if held == "lower id" else high
    responses = race(lambda db: lock_member(db, ws_id, held_member), [requests[name] for name in order])
    codes = {name: r.status_code for name, r in zip(order, responses, strict=True)}
    assert codes["demote"] == 200
    # 409: adding ran first, but an admin can't have a project role. 404: the caller was demoted
    # first, so they can't see the project.
    assert codes["add"] in (404, 409)
    assert saved_roles(project_id) == {} and role_changes(project_id) == []
