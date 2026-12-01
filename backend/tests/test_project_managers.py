"""Assigning and unassigning project managers, losing the manager role, and changes at the same moment."""
import uuid

import pytest
from sqlalchemy import select

from app.db.models import ActivityLog, ProjectManager, User
from app.db.session import SessionLocal
from app.projects import service
from app.team import service as team_service
from tests.api_fixtures import (
    Person,
    add_manager,
    change_member,
    get_project,
    join,
    lock_member,
    make_project,
    make_workspace,
    overlap,
    project_logs,
    project_url,
    race,
    saved_project,
    set_archived,
    set_project,
    set_role,
)

READ_ONLY = "Restore this project before changing it."
NOT_A_MANAGER = "Only people with the manager role can be assigned."
NOT_ASSIGNED = "This person is not assigned to the project"
ARCHIVED = pytest.mark.parametrize("archived", [False, True], ids=["active", "archived"])
# What happens to a manager. None means they are removed from the workspace.
LOST = pytest.mark.parametrize("lost", ["admin", "member", "viewer", None],
                               ids=["admin", "member", "viewer", "removed"])


@pytest.fixture
def project(client, team):
    ws_id, p = team
    return make_project(client, ws_id, p["admin"])


def managers_url(ws_id, project_id, user_id):
    return f"{project_url(ws_id, project_id)}/managers/{user_id}"


def assign(client, ws_id, project_id, by: Person, user_id):
    return client.put(managers_url(ws_id, project_id, user_id), headers=by.headers)


def unassign(client, ws_id, project_id, by: Person, user_id):
    return client.delete(managers_url(ws_id, project_id, user_id), headers=by.headers)


def edit(client, ws_id, project_id, by: Person, **body):
    return client.patch(project_url(ws_id, project_id), json=body, headers=by.headers)


def assigned(*project_ids):
    """Assignments saved for these projects, whatever the people's roles are now."""
    with SessionLocal() as db:
        rows = db.execute(select(ProjectManager.project_id, ProjectManager.user_id)
                          .where(ProjectManager.project_id.in_([uuid.UUID(i) for i in project_ids])))
        return {(str(project_id), str(user_id)) for project_id, user_id in rows}


def state(project_id):
    return saved_project(project_id), assigned(project_id)


def manager_changes(project_id):
    """(who did it, old, new) for each assignment log row, oldest first."""
    rows = []
    for log in project_logs(project_id):
        if "manager" in log.changes:
            assert list(log.changes) == ["manager"]  # one person per row, and nothing else
            assert (log.entity_type, log.action, str(log.entity_id)) == ("project", "updated", project_id)
            rows.append((str(log.actor_id), log.changes["manager"]["old"], log.changes["manager"]["new"]))
    return rows


# ---------- assign and unassign ----------

def test_assign_and_unassign_several_managers(client, person, team, project):
    ws_id, p = team
    admin, project_id = p["admin"], project["id"]
    amna, zara = person("Amna Ali"), person("Zara Zia")
    for manager in (zara, amna):
        join(client, ws_id, admin, manager, "manager")
    row_before = saved_project(project_id)[0]
    amna_out = {"user_id": amna.id, "full_name": "Amna Ali"}
    zara_out = {"user_id": zara.id, "full_name": "Zara Zia"}
    assert edit(client, ws_id, project_id, zara, version=1).status_code == 403

    r = assign(client, ws_id, project_id, admin, zara.id)
    assert r.status_code == 200 and r.json() == project | {"managers": [zara_out]}
    r = assign(client, ws_id, project_id, admin, amna.id)
    assert r.status_code == 200 and r.json() == project | {"managers": [amna_out, zara_out]}
    assert get_project(client, ws_id, project_id, admin) == r.json()  # it was committed
    for manager in (amna, zara):
        assert edit(client, ws_id, project_id, manager, version=1).status_code == 200

    r = unassign(client, ws_id, project_id, admin, zara.id)
    assert r.status_code == 204 and r.content == b""
    assert get_project(client, ws_id, project_id, admin)["managers"] == [amna_out]
    assert edit(client, ws_id, project_id, zara, version=1).status_code == 403
    assert edit(client, ws_id, project_id, amna, version=1).status_code == 200

    assert manager_changes(project_id) == [
        (admin.id, None, zara.id), (admin.id, None, amna.id), (admin.id, zara.id, None),
    ]
    assert all(str(log.workspace_id) == ws_id for log in project_logs(project_id))
    assert saved_project(project_id)[0] == row_before  # not even the version


def test_assigning_does_not_make_an_open_edit_form_old(client, team, project):
    ws_id, p = team
    assert assign(client, ws_id, project["id"], p["admin"], p["manager"].id).status_code == 200
    r = edit(client, ws_id, project["id"], p["manager"], version=project["version"], name="Saved")
    assert r.status_code == 200 and r.json()["name"] == "Saved"


def test_repeats(client, team, project):
    """Assigning again changes nothing. Unassigning again is a 404."""
    ws_id, p = team
    args = client, ws_id, project["id"], p["admin"], p["manager"].id
    first = assign(*args)
    before = state(project["id"])
    again = assign(*args)
    assert again.status_code == 200 and again.json() == first.json()
    assert state(project["id"]) == before

    assert unassign(*args).status_code == 204
    before = state(project["id"])
    r = unassign(*args)
    assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert state(project["id"]) == before


@pytest.mark.parametrize("role", ["admin", "member", "viewer"])
def test_only_managers_can_be_assigned(client, team, project, role):
    ws_id, p = team
    before = state(project["id"])
    r = assign(client, ws_id, project["id"], p["admin"], p[role].id)
    assert r.status_code == 409 and r.json()["detail"] == NOT_A_MANAGER
    r = unassign(client, ws_id, project["id"], p["admin"], p[role].id)
    assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert state(project["id"]) == before


def test_people_outside_the_workspace_are_not_found(client, person, team, project):
    ws_id, p = team
    outsider = person("Outsider")
    other = make_workspace(client, outsider)
    join(client, other, outsider, p["member"], "manager")  # a manager, but only in the other workspace
    before = state(project["id"])
    for user_id in (uuid.uuid4(), outsider.id):
        r = assign(client, ws_id, project["id"], p["admin"], user_id)
        assert r.status_code == 404 and r.json()["detail"] == "Member not found"
        r = unassign(client, ws_id, project["id"], p["admin"], user_id)
        assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert assign(client, ws_id, project["id"], p["admin"], p["member"].id).status_code == 409
    assert state(project["id"]) == before


def test_archived_project_managers_cannot_change_until_restored(client, person, team, project):
    """Always the same error, even for a repeat or someone who can't be assigned."""
    ws_id, p = team
    spare = person("Spare Manager")
    join(client, ws_id, p["admin"], spare, "manager")
    add_manager(ws_id, project["id"], p["manager"])
    set_archived(project["id"])
    before = state(project["id"])
    for user_id in (p["manager"].id, spare.id, p["member"].id, uuid.uuid4()):
        for change in (assign, unassign):
            r = change(client, ws_id, project["id"], p["admin"], user_id)
            assert r.status_code == 409 and r.json()["detail"] == READ_ONLY
    assert state(project["id"]) == before

    restored = client.post(f"{project_url(ws_id, project['id'])}/restore", headers=p["manager"].headers)
    assert restored.status_code == 200
    assert assign(client, ws_id, project["id"], p["admin"], spare.id).status_code == 200
    assert unassign(client, ws_id, project["id"], p["admin"], p["manager"].id).status_code == 204
    assert assigned(project["id"]) == {(project["id"], spare.id)}


# ---------- who may assign ----------

@ARCHIVED
def test_only_admins_can_assign(client, person, team, project, archived):
    """Not even a manager who is assigned to the project, including for themselves."""
    ws_id, p = team
    outsider = person("Outsider")
    make_workspace(client, outsider)  # being an admin somewhere else doesn't help
    add_manager(ws_id, project["id"], p["manager"])
    if archived:
        set_archived(project["id"])
    before = state(project["id"])
    callers = [({}, 401), (outsider.headers, 404),
               *[(p[role].headers, 403) for role in ("manager", "member", "viewer")]]
    for headers, code in callers:
        for method in ("PUT", "DELETE"):
            r = client.request(method, managers_url(ws_id, project["id"], p["manager"].id), headers=headers)
            assert r.status_code == code, (method, r.text)
    assert state(project["id"]) == before


def test_unknown_template_and_other_workspace_projects_are_not_found(client, team, project):
    """Even for an admin of both workspaces."""
    ws_id, p = team
    admin, manager = p["admin"], p["manager"]
    other = make_workspace(client, admin)
    theirs = make_project(client, other, admin)["id"]
    join(client, other, admin, manager, "manager")
    add_manager(other, theirs, manager)
    add_manager(ws_id, project["id"], manager)
    set_project(project["id"], is_template=True)
    before = state(theirs), state(project["id"])
    for project_id in (uuid.uuid4(), theirs, project["id"]):
        for change in (assign, unassign):
            r = change(client, ws_id, project_id, admin, manager.id)
            assert r.status_code == 404 and r.json()["detail"] == "Project not found"
    assert (state(theirs), state(project["id"])) == before
    for change in (assign, unassign):
        assert change(client, ws_id, "nope", admin, manager.id).status_code == 422
        assert change(client, ws_id, theirs, admin, "nope").status_code == 422


# ---------- losing the manager role ----------

@LOST
def test_losing_the_role_clears_and_logs_every_assignment(client, person, team, lost):
    """On active and archived projects. Other people and other workspaces keep theirs."""
    ws_id, p = team
    admin, manager, other_manager = p["admin"], p["manager"], person("Other Manager")
    join(client, ws_id, admin, other_manager, "manager")
    active, archived, unrelated = (make_project(client, ws_id, admin, key=key)["id"] for key in ("ACT", "OLD", "ELSE"))
    other = make_workspace(client, admin)
    join(client, other, admin, manager, "manager")
    theirs = make_project(client, other, admin)["id"]
    for ws, project_id, m in ((ws_id, active, manager), (ws_id, archived, manager), (other, theirs, manager),
                              (ws_id, active, other_manager), (ws_id, unrelated, other_manager)):
        add_manager(ws, project_id, m)
    set_archived(archived)
    rows = [saved_project(i)[0] for i in (active, archived)]

    assert change_member(client, ws_id, admin, manager, lost).status_code in (200, 204)
    kept = {(active, other_manager.id), (unrelated, other_manager.id), (theirs, manager.id)}
    assert assigned(active, archived, unrelated, theirs) == kept
    for project_id in (active, archived):
        assert manager_changes(project_id) == [(admin.id, manager.id, None)]
    for project_id in (unrelated, theirs):
        assert manager_changes(project_id) == []
    assert [saved_project(i)[0] for i in (active, archived)] == rows  # still the same version, still archived
    with SessionLocal() as db:
        log = db.scalars(select(ActivityLog).where(
            ActivityLog.workspace_id == uuid.UUID(ws_id), ActivityLog.entity_type == "membership",
            ActivityLog.entity_id == uuid.UUID(manager.id)).order_by(ActivityLog.id.desc())).first()
    expected = ("deleted", {"role": "manager"}) if lost is None else (
        "updated", {"role": {"old": "manager", "new": lost}})
    assert (log.action, log.changes) == expected

    # Getting the role back doesn't bring the assignments back.
    if lost is None:
        join(client, ws_id, admin, manager, "manager")
    else:
        assert change_member(client, ws_id, admin, manager, "manager").status_code == 200
    assert get_project(client, ws_id, active, manager)["can_manage"] is False
    assert edit(client, ws_id, active, manager, version=1).status_code == 403
    assert assigned(active, archived, unrelated, theirs) == kept


def test_setting_the_same_role_keeps_assignments(client, team, project):
    ws_id, p = team
    add_manager(ws_id, project["id"], p["manager"])
    before = state(project["id"])
    assert change_member(client, ws_id, p["admin"], p["manager"], "manager").status_code == 200
    assert state(project["id"]) == before


def test_nothing_is_cleared_if_the_last_admin_rule_blocks_the_removal(client, team, project):
    """The app never leaves an admin with an assignment. This proves the clearing is undone too."""
    ws_id, p = team
    last_admin = p["manager"]
    add_manager(ws_id, project["id"], last_admin)
    set_role(ws_id, last_admin, "admin")  # directly, so they keep the assignment
    set_role(ws_id, p["admin"], "member")
    before = state(project["id"])
    r = change_member(client, ws_id, last_admin, last_admin, None)
    assert r.status_code == 409 and r.json()["detail"] == "Add another admin first."
    assert state(project["id"]) == before
    assert assigned(project["id"]) == {(project["id"], last_admin.id)}


# ---------- changes at the same moment ----------

def change_in(db, change, ws_id, project_id, by: Person, target: Person, lost=None):
    """Make a change as the API does, but don't commit it."""
    actor, ws, pid = db.get(User, uuid.UUID(by.id)), uuid.UUID(ws_id), uuid.UUID(project_id)
    user_id = uuid.UUID(target.id)
    match change:
        case "assign":
            service.assign_manager(db, actor, ws, pid, user_id)
        case "unassign":
            service.unassign_manager(db, actor, ws, pid, user_id)
        case "archive":
            service.archive_project(db, actor, service.get_project(db, ws, pid, lock=True))
        case "lose role" if lost is None:
            team_service.remove_member(db, actor, ws, user_id)
        case "lose role":
            team_service.change_role(db, actor, ws, user_id, lost)


def test_two_assigns_or_unassigns_at_once(client, team, project):
    ws_id, p = team
    admin, manager, project_id = p["admin"], p["manager"], project["id"]
    r = overlap(lambda db: change_in(db, "assign", ws_id, project_id, admin, manager),
                lambda: assign(client, ws_id, project_id, admin, manager.id))
    assert r.status_code == 200 and [m["user_id"] for m in r.json()["managers"]] == [manager.id]
    assert manager_changes(project_id) == [(admin.id, None, manager.id)]

    r = overlap(lambda db: change_in(db, "unassign", ws_id, project_id, admin, manager),
                lambda: unassign(client, ws_id, project_id, admin, manager.id))
    assert r.status_code == 404 and r.json()["detail"] == NOT_ASSIGNED
    assert manager_changes(project_id)[1:] == [(admin.id, manager.id, None)]
    assert assigned(project_id) == set()


@pytest.mark.parametrize("change", [assign, unassign])
def test_project_is_archived_first(client, team, project, change):
    ws_id, p = team
    if change is unassign:
        add_manager(ws_id, project["id"], p["manager"])
    before = assigned(project["id"])
    r = overlap(lambda db: change_in(db, "archive", ws_id, project["id"], p["admin"], p["manager"]),
                lambda: change(client, ws_id, project["id"], p["admin"], p["manager"].id))
    assert r.status_code == 409 and r.json()["detail"] == READ_ONLY
    assert assigned(project["id"]) == before and manager_changes(project["id"]) == []


@LOST
@pytest.mark.parametrize("change", ["assign", "unassign"])
def test_project_change_first_then_they_lose_the_role(client, team, two_admins, project, change, lost):
    """A new assignment is cleared too, and every removal is logged exactly once.

    Two different admins, so an unassign and a role change only meet at the assignment row.
    """
    ws_id, admin, other_admin = two_admins
    manager, project_id = team[1]["manager"], project["id"]
    if change == "unassign":
        add_manager(ws_id, project_id, manager)
    r = overlap(lambda db: change_in(db, change, ws_id, project_id, admin, manager),
                lambda: change_member(client, ws_id, other_admin, manager, lost))
    assert r.status_code in (200, 204), r.text
    assert assigned(project_id) == set()
    added = [(admin.id, None, manager.id)] if change == "assign" else []
    removed_by = other_admin if change == "assign" else admin
    assert manager_changes(project_id) == [*added, (removed_by.id, manager.id, None)]


@LOST
@pytest.mark.parametrize("change", ["assign", "unassign"])
def test_they_lose_the_role_first_then_the_project_changes(client, team, two_admins, project, change, lost):
    ws_id, admin, other_admin = two_admins
    manager, project_id = team[1]["manager"], project["id"]
    if change == "unassign":
        add_manager(ws_id, project_id, manager)
    request = assign if change == "assign" else unassign
    r = overlap(lambda db: change_in(db, "lose role", ws_id, project_id, other_admin, manager, lost),
                lambda: request(client, ws_id, project_id, admin, manager.id))
    if change == "unassign":
        expected = 404, NOT_ASSIGNED
    else:
        expected = (404, "Member not found") if lost is None else (409, NOT_A_MANAGER)
    assert (r.status_code, r.json()["detail"]) == expected
    assert assigned(project_id) == set()
    assert manager_changes(project_id) == (
        [(other_admin.id, manager.id, None)] if change == "unassign" else [])


@pytest.mark.parametrize("held", ["lower id", "higher id"])
@pytest.mark.parametrize("sent_first", ["assign", "demote"])
@pytest.mark.parametrize("caller", ["lower id", "higher id"])
def test_admin_assigns_someone_who_is_demoting_them(client, two_admins, caller, sent_first, held):
    """Both requests need both memberships. They must lock them in the same order."""
    ws_id, low, high = two_admins
    assigner, demoter = (low, high) if caller == "lower id" else (high, low)
    project_id = make_project(client, ws_id, low)["id"]
    requests = {"assign": lambda: assign(client, ws_id, project_id, assigner, demoter.id),
                "demote": lambda: change_member(client, ws_id, demoter, assigner, "member")}
    order = sorted(requests, key=lambda name: name != sent_first)
    held_member = low if held == "lower id" else high
    responses = race(lambda db: lock_member(db, ws_id, held_member), [requests[name] for name in order])
    codes = {name: r.status_code for name, r in zip(order, responses, strict=True)}
    assert codes["demote"] == 200
    # 409: the assignment ran first, but an admin can't be assigned. 403: they were demoted first.
    assert codes["assign"] in (403, 409)
    assert assigned(project_id) == set() and manager_changes(project_id) == []
