"""Editing, archiving and restoring projects: rules, logs, who may do it, and changes at the same moment."""
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.db.models import Project, ProjectManager, User
from app.db.session import SessionLocal
from app.projects import service
from app.projects.schemas import ProjectUpdate
from tests.api_fixtures import (
    Person,
    add_manager,
    get_project,
    list_projects,
    make_project,
    make_workspace,
    overlap,
    project_logs,
    project_url,
    role_sql,
    saved_project,
    set_archived,
    set_project,
)

STALE = "Someone else changed this project. Reload and try again."
READ_ONLY = "Restore this project before changing it."
NOT_ASSIGNED = "You can only manage projects assigned to you"
WRONG_ROLE = "Only admins and assigned managers can change projects"
ARCHIVED = pytest.mark.parametrize("archived", [False, True], ids=["active", "archived"])
ACTION = pytest.mark.parametrize("action", ["edit", "archive", "restore"])


@pytest.fixture
def project(client, team):
    """An active project, assigned to the team's manager."""
    ws_id, p = team
    made = make_project(client, ws_id, p["admin"], description="First plan")
    add_manager(ws_id, made["id"], p["manager"])
    return get_project(client, ws_id, made["id"], p["admin"])


def edit(client, ws_id, project_id, by: Person, **body):
    return client.patch(project_url(ws_id, project_id), json=body, headers=by.headers)


def act(client, ws_id, project_id, by: Person | None, action):
    """Call the edit, archive or restore route. The edit is valid for a project at version 1."""
    url, headers = project_url(ws_id, project_id), by.headers if by else {}
    if action == "edit":
        return client.patch(url, json={"version": 1, "name": "Changed"}, headers=headers)
    return client.post(f"{url}/{action}", headers=headers)


def actions(project_id):
    return [log.action for log in project_logs(project_id)]


# ---------- edit ----------

@pytest.mark.parametrize("role", ["admin", "manager"])
def test_edit_saves_and_logs_only_changed_fields(client, team, project, role):
    ws_id, p = team
    r = edit(client, ws_id, project["id"], p[role], version=1, name="  Website 2 ", description="First plan",
             start_date="2026-12-02", target_end_date="2026-12-31")
    assert r.status_code == 200
    assert r.json() == project | {"name": "Website 2", "start_date": "2026-12-02", "version": 2}
    assert get_project(client, ws_id, project["id"], p[role]) == r.json()  # it was committed

    log = project_logs(project["id"])[-1]
    assert (log.entity_type, log.action, str(log.entity_id)) == ("project", "updated", project["id"])
    assert (str(log.workspace_id), str(log.project_id)) == (ws_id, project["id"])
    assert str(log.actor_id) == p[role].id
    assert log.changes == {"name": {"old": "Website", "new": "Website 2"},
                           "start_date": {"old": "2026-12-01", "new": "2026-12-02"}}
    assert actions(project["id"]) == ["created", "updated"]


@pytest.mark.parametrize("body", [
    {},
    {"name": " Website ", "description": "First plan", "start_date": "2026-12-01", "target_end_date": "2026-12-31"},
    {"name": None, "description": None, "start_date": None, "target_end_date": None},
], ids=["version only", "same values", "nulls"])
def test_edit_without_changes_saves_and_logs_nothing(client, team, project, body):
    ws_id, p = team
    before = saved_project(project["id"])
    r = edit(client, ws_id, project["id"], p["admin"], version=1, **body)
    assert r.status_code == 200 and r.json() == project
    assert saved_project(project["id"]) == before


@pytest.mark.parametrize("blank", ["", " \n "])
def test_blank_description_clears_it(client, team, project, blank):
    ws_id, p = team
    r = edit(client, ws_id, project["id"], p["admin"], version=1, description=blank)
    assert r.status_code == 200 and r.json()["description"] is None
    assert project_logs(project["id"])[-1].changes == {"description": {"old": "First plan", "new": None}}
    # It's already empty, so clearing it again changes nothing.
    again = edit(client, ws_id, project["id"], p["admin"], version=2, description=blank)
    assert again.status_code == 200 and again.json()["version"] == 2
    assert actions(project["id"]) == ["created", "updated"]


@pytest.mark.parametrize("body", [
    {"start_date": "2027-01-01"},  # after the saved target
    {"target_end_date": "2026-11-30"},  # before the saved start
    {"start_date": "2027-02-02", "target_end_date": "2027-02-01", "name": "Not saved"},
])
def test_dates_in_the_wrong_order_conflict(client, team, project, body):
    """Changing one date checks it against the saved one."""
    ws_id, p = team
    before = saved_project(project["id"])
    r = edit(client, ws_id, project["id"], p["admin"], version=1, **body)
    assert r.status_code == 409
    assert r.json()["detail"] == "The target end date can't be before the start date."
    assert saved_project(project["id"]) == before


@pytest.mark.parametrize("body", [
    {"start_date": "2026-12-31"},  # same day as the saved target
    {"start_date": "2027-02-01", "target_end_date": "2027-02-02"},  # both after the saved dates
])
def test_valid_date_changes(client, team, project, body):
    ws_id, p = team
    r = edit(client, ws_id, project["id"], p["admin"], version=1, **body)
    assert r.status_code == 200 and r.json() == project | body | {"version": 2}


BAD_VALUES = {
    "version": [None, 0, -1, "latest"],
    "name": ["", "   ", "x" * 121, "a\0b", 5],
    "description": ["x" * 2001, "a\0b", 5],
    "start_date": ["", "soon", "2026-02-30"],
    "target_end_date": ["", "soon", "2026-02-30"],
    # Never editable. Refused instead of ignored.
    "key": ["NEW", "WEB"],
    "is_template": [True],
    "archived_at": [None, "2026-01-01T00:00:00Z"],
    "managers": [[]],
}


@pytest.mark.parametrize("field", BAD_VALUES)
def test_invalid_edit(client, team, project, field):
    ws_id, p = team
    before = saved_project(project["id"])
    for value in BAD_VALUES[field]:
        r = edit(client, ws_id, project["id"], p["admin"], **{"version": 1, "name": "Not saved", field: value})
        assert r.status_code == 422, (value, r.status_code)
        assert {e["loc"][1] for e in r.json()["detail"]} == {field}, value
    assert saved_project(project["id"]) == before


# ---------- version ----------

def test_version_is_required(client, team, project):
    ws_id, p = team
    before = saved_project(project["id"])
    assert edit(client, ws_id, project["id"], p["admin"], name="Not saved").status_code == 422
    assert saved_project(project["id"]) == before


@pytest.mark.parametrize("version", [1, 3], ids=["old", "not reached yet"])
@pytest.mark.parametrize("body", [{"name": "Not saved"}, {}, {"name": "Second"}],
                         ids=["new value", "version only", "same value"])
def test_wrong_version_conflicts_even_without_changes(client, team, project, version, body):
    ws_id, p = team
    assert edit(client, ws_id, project["id"], p["admin"], version=1, name="Second").json()["version"] == 2
    before = saved_project(project["id"])
    r = edit(client, ws_id, project["id"], p["manager"], version=version, **body)
    assert r.status_code == 409 and r.json()["detail"] == STALE
    assert saved_project(project["id"]) == before


# ---------- archive and restore ----------

@pytest.mark.parametrize("role", ["admin", "manager"])
def test_archive_then_restore_keeps_everything(client, team, project, role):
    ws_id, p = team
    by = p[role]
    start = datetime.now(UTC)
    archived = act(client, ws_id, project["id"], by, "archive")
    assert archived.status_code == 200
    at = datetime.fromisoformat(archived.json()["archived_at"])
    assert start <= at <= datetime.now(UTC)
    # Same key, managers and data. can_manage stays true, so the UI can offer Restore.
    assert archived.json() == project | {"archived_at": archived.json()["archived_at"], "version": 2}
    assert list_projects(client, ws_id, by) == []
    listed = list_projects(client, ws_id, by, archived=True)
    assert [x["id"] for x in listed] == [project["id"]]
    assert datetime.fromisoformat(listed[0]["archived_at"]) == at

    restored = act(client, ws_id, project["id"], by, "restore")
    assert restored.status_code == 200 and restored.json() == project | {"version": 3}
    assert list_projects(client, ws_id, by) == [restored.json()]
    assert list_projects(client, ws_id, by, archived=True) == []

    _, archive_log, restore_log = project_logs(project["id"])
    for log, action in ((archive_log, "archived"), (restore_log, "unarchived")):
        assert (log.entity_type, log.action, str(log.entity_id)) == ("project", action, project["id"])
        assert (str(log.workspace_id), str(log.actor_id)) == (ws_id, by.id)
    logged = at.isoformat()  # exactly the same text in both rows
    assert archive_log.changes == {"archived_at": {"old": None, "new": logged}}
    assert restore_log.changes == {"archived_at": {"old": logged, "new": None}}


def test_repeating_archive_or_restore_changes_nothing(client, team, project):
    ws_id, p = team
    for action, log_actions in (("restore", ["created"]), ("archive", ["created", "archived"]),
                                ("restore", ["created", "archived", "unarchived"])):
        assert act(client, ws_id, project["id"], p["manager"], action).status_code == 200
        before = saved_project(project["id"])
        repeat = act(client, ws_id, project["id"], p["admin"], action)
        assert repeat.status_code == 200
        assert repeat.json() == get_project(client, ws_id, project["id"], p["admin"])
        assert saved_project(project["id"]) == before
        assert actions(project["id"]) == log_actions


@pytest.mark.parametrize("version", [1, 2], ids=["old version", "current version"])
@pytest.mark.parametrize("role", ["admin", "manager"])
def test_archived_project_is_read_only_until_restored(client, team, project, role, version):
    ws_id, p = team
    by = p[role]
    assert act(client, ws_id, project["id"], by, "archive").json()["version"] == 2
    before = saved_project(project["id"])
    for body in ({"name": "Not saved"}, {}):
        r = edit(client, ws_id, project["id"], by, version=version, **body)
        assert r.status_code == 409 and r.json()["detail"] == READ_ONLY
    assert saved_project(project["id"]) == before

    assert act(client, ws_id, project["id"], by, "restore").json()["version"] == 3
    r = edit(client, ws_id, project["id"], by, version=3, name="Saved")
    assert r.status_code == 200 and r.json()["name"] == "Saved"


# ---------- who may change a project ----------

@ACTION
@ARCHIVED
def test_login_is_required(client, team, project, action, archived):
    ws_id, _ = team
    if archived:
        set_archived(project["id"])
    before = saved_project(project["id"])
    assert act(client, ws_id, project["id"], None, action).status_code == 401
    assert saved_project(project["id"]) == before


@ACTION
@ARCHIVED
def test_outsiders_get_404(client, person, team, project, action, archived):
    ws_id, _ = team
    outsider = person("Outsider")
    make_workspace(client, outsider)  # being an admin somewhere else doesn't help
    if archived:
        set_archived(project["id"])
    before = saved_project(project["id"])
    assert act(client, ws_id, project["id"], outsider, action).status_code == 404
    assert saved_project(project["id"]) == before


@ACTION
@ARCHIVED
@pytest.mark.parametrize("role", ["member", "viewer"])
def test_members_and_viewers_get_403(client, team, project, action, archived, role):
    ws_id, p = team
    if archived:
        set_archived(project["id"])
    before = saved_project(project["id"])
    assert act(client, ws_id, project["id"], p[role], action).status_code == 403
    # They are refused before the project is loaded, so an unknown id looks the same.
    assert act(client, ws_id, uuid.uuid4(), p[role], action).status_code == 403
    assert saved_project(project["id"]) == before


@ACTION
@ARCHIVED
def test_unassigned_manager_gets_403(client, team, project, action, archived):
    """Even when they manage another project. Admins don't need to be assigned."""
    ws_id, p = team
    other = make_project(client, ws_id, p["admin"], key="OTHER")["id"]
    if archived:
        set_archived(other)
    before = saved_project(other)
    r = act(client, ws_id, other, p["manager"], action)
    assert r.status_code == 403 and r.json()["detail"] == NOT_ASSIGNED
    assert saved_project(other) == before


@ACTION
@pytest.mark.parametrize("role", ["member", "viewer"])
def test_leftover_assignment_gives_no_access(client, team, project, action, role):
    ws_id, p = team
    with SessionLocal() as db:  # directly, so the app can't clear the assignment
        db.execute(role_sql(ws_id, p["manager"], role))
        db.commit()
        assert db.get(ProjectManager, (uuid.UUID(project["id"]), uuid.UUID(p["manager"].id))) is not None
    before = saved_project(project["id"])
    assert act(client, ws_id, project["id"], p["manager"], action).status_code == 403
    assert saved_project(project["id"]) == before


@ACTION
def test_unknown_template_and_other_workspace_projects_are_not_found(client, team, project, action):
    """Even for an admin of both workspaces, and for a manager assigned to the template."""
    ws_id, p = team
    theirs = make_project(client, make_workspace(client, p["admin"]), p["admin"])["id"]
    set_project(project["id"], is_template=True)
    before = saved_project(theirs), saved_project(project["id"])
    for by, project_id in ((p["admin"], uuid.uuid4()), (p["admin"], theirs), (p["manager"], theirs),
                           (p["admin"], project["id"]), (p["manager"], project["id"])):
        r = act(client, ws_id, project_id, by, action)
        assert r.status_code == 404 and r.json()["detail"] == "Project not found"
    assert (saved_project(theirs), saved_project(project["id"])) == before
    assert act(client, ws_id, "nope", p["admin"], action).status_code == 422


# ---------- changes at the same moment ----------

def change_in(db, ws_id, project_id, by: Person, action):
    """Lock the project and change it, like the API does, but don't commit."""
    locked = service.get_project(db, uuid.UUID(ws_id), uuid.UUID(project_id), lock=True)
    actor = db.get(User, uuid.UUID(by.id))
    match action:
        case "edit":
            service.update_project(db, actor, locked, ProjectUpdate(version=locked.version, name="First"))
        case "archive":
            service.archive_project(db, actor, locked)
        case "restore":
            service.restore_project(db, actor, locked)


def test_two_edits_from_the_same_version(client, team, project):
    ws_id, p = team
    r = overlap(lambda db: change_in(db, ws_id, project["id"], p["admin"], "edit"),
                lambda: edit(client, ws_id, project["id"], p["manager"], version=1, description="Second"))
    assert r.status_code == 409 and r.json()["detail"] == STALE
    after = get_project(client, ws_id, project["id"], p["admin"])
    assert after == project | {"name": "First", "version": 2}
    assert actions(project["id"]) == ["created", "updated"]


@pytest.mark.parametrize(("first", "second", "code", "log_actions"), [
    ("archive", "edit", 409, ["archived"]),
    ("edit", "archive", 200, ["updated", "archived"]),
    ("archive", "archive", 200, ["archived"]),
    ("archive", "restore", 200, ["archived", "unarchived"]),
])
def test_changes_to_an_active_project_at_once(client, team, project, first, second, code, log_actions):
    """The second request waits, then works with what the first one saved."""
    ws_id, p = team
    r = overlap(lambda db: change_in(db, ws_id, project["id"], p["admin"], first),
                lambda: act(client, ws_id, project["id"], p["manager"], second))
    assert r.status_code == code, r.text
    if code == 409:
        assert r.json()["detail"] == READ_ONLY
    assert actions(project["id"]) == ["created", *log_actions]
    after = get_project(client, ws_id, project["id"], p["admin"])
    assert after["version"] == 1 + len(log_actions)
    assert (after["archived_at"] is not None) == (log_actions[-1] == "archived")


def test_two_restores_at_once(client, team, project):
    ws_id, p = team
    set_archived(project["id"])
    r = overlap(lambda db: change_in(db, ws_id, project["id"], p["admin"], "restore"),
                lambda: act(client, ws_id, project["id"], p["manager"], "restore"))
    assert r.status_code == 200 and r.json()["archived_at"] is None
    assert actions(project["id"]) == ["created", "unarchived"]


@ACTION
@pytest.mark.parametrize(("change", "detail"), [
    ("unassigned", NOT_ASSIGNED), ("member", WRONG_ROLE), ("viewer", WRONG_ROLE), ("admin", None),
])
def test_manager_changes_while_waiting_for_the_project(client, team, project, action, change, detail):
    """The request uses their current access. Someone who became an admin can still make the change."""
    ws_id, p = team
    if action == "restore":
        set_archived(project["id"])
    before = saved_project(project["id"])

    def change_access(db):
        service.get_project(db, uuid.UUID(ws_id), uuid.UUID(project["id"]), lock=True)
        if change == "unassigned":
            db.execute(delete(ProjectManager).where(ProjectManager.user_id == uuid.UUID(p["manager"].id)))
        else:
            db.execute(role_sql(ws_id, p["manager"], change))

    r = overlap(change_access, lambda: act(client, ws_id, project["id"], p["manager"], action))
    if detail is None:
        assert r.status_code == 200 and r.json()["can_manage"] is True
        assert saved_project(project["id"]) != before
    else:
        assert r.status_code == 403 and r.json()["detail"] == detail
        assert saved_project(project["id"]) == before


# ---------- locking ----------

def test_locking_a_project_reads_its_current_values(client, team, project):
    ws_id, p = team
    ids = uuid.UUID(ws_id), uuid.UUID(project["id"])
    with SessionLocal() as db:
        # Keep `loaded` in a variable: SQLAlchemy forgets objects nothing refers to.
        loaded = service.get_project(db, *ids)
        assert edit(client, ws_id, project["id"], p["admin"], version=1, name="New").status_code == 200
        assert loaded.version == 1  # still the old value
        locked = service.get_project(db, *ids, lock=True)
        assert locked is loaded and (locked.version, locked.name) == (2, "New")
        with pytest.raises(HTTPException) as e:
            service.update_project(db, db.get(User, uuid.UUID(p["admin"].id)), locked,
                                   ProjectUpdate(version=1, name="Not saved"))
    assert e.value.status_code == 409
    assert get_project(client, ws_id, project["id"], p["admin"])["name"] == "New"


def test_project_lock_does_not_block_new_log_rows(team, project):
    """A log row's foreign key takes this lock on the project. FOR UPDATE would block it."""
    ws_id, _ = team
    ids = uuid.UUID(ws_id), uuid.UUID(project["id"])
    with SessionLocal() as db, SessionLocal() as other:
        service.get_project(db, *ids, lock=True)
        key_share = select(Project.id).where(Project.id == ids[1]).with_for_update(
            read=True, key_share=True, nowait=True)  # fails at once if it would have to wait
        assert other.scalar(key_share) == ids[1]
