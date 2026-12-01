"""Project routes: creating, listing, opening, input checks, and who may call each route."""
import uuid
from datetime import date

import pytest
from sqlalchemy import event, func, select, update

from app.db.models import ActivityLog, Membership, Project, ProjectManager
from app.db.session import SessionLocal, engine
from tests.api_fixtures import (
    add_manager,
    create_project,
    get_project,
    join,
    list_projects,
    make_project,
    make_workspace,
    project_body,
    project_url,
    set_archived,
    set_project,
)

ARCHIVED = pytest.mark.parametrize("archived", [False, True], ids=["active", "archived"])


def saved_counts(ws_id):
    """How many projects and project log rows exist, to prove a refused request saved nothing."""
    ws = uuid.UUID(ws_id)
    with SessionLocal() as db:
        projects = db.scalar(select(func.count()).select_from(Project).where(Project.workspace_id == ws))
        logs = db.scalar(select(func.count()).select_from(ActivityLog).where(
            ActivityLog.workspace_id == ws, ActivityLog.entity_type == "project"))
        return projects, logs


# ---------- create ----------

def test_admin_creates_project_and_it_is_logged(client, team):
    ws_id, p = team
    body = make_project(client, ws_id, p["admin"], name="  Website Redesign ", key=" web ",
                        description=" New look ")
    project_id = uuid.UUID(body["id"])
    assert body == {
        "id": str(project_id), "key": "WEB", "name": "Website Redesign", "description": "New look",
        "start_date": "2026-12-01", "target_end_date": "2026-12-31", "projected_end_date": None,
        "archived_at": None, "version": 1, "managers": [], "can_manage": True,
    }
    assert get_project(client, ws_id, project_id, p["admin"]) == body  # it was committed

    with SessionLocal() as db:
        project = db.get(Project, project_id)
        assert project.workspace_id == uuid.UUID(ws_id) and project.created_by == uuid.UUID(p["admin"].id)
        assert project.is_template is False and project.next_task_number == 1
        assert project.scheduled_at is None
        log = db.scalars(select(ActivityLog).where(ActivityLog.entity_id == project_id)).one()
    assert (log.entity_type, log.action) == ("project", "created")
    assert (log.workspace_id, log.project_id) == (uuid.UUID(ws_id), project_id)
    assert log.actor_id == uuid.UUID(p["admin"].id)
    assert log.changes == {"key": "WEB", "name": "Website Redesign", "description": "New look",
                           "start_date": "2026-12-01", "target_end_date": "2026-12-31"}


@pytest.mark.parametrize("body", [{}, {"description": None}, {"description": ""}, {"description": " \n "}])
def test_blank_description_is_saved_as_null(client, team, body):
    ws_id, p = team
    project = make_project(client, ws_id, p["admin"], **body)
    assert project["description"] is None
    with SessionLocal() as db:
        assert db.get(Project, uuid.UUID(project["id"])).description is None


def test_names_can_repeat(client, team):
    ws_id, p = team
    make_project(client, ws_id, p["admin"], key="ONE")
    make_project(client, ws_id, p["admin"], key="TWO")


def test_server_fields_in_the_request_are_ignored(client, team):
    ws_id, p = team
    project = make_project(client, ws_id, p["admin"], is_template=True, version=9,
                           archived_at="2026-01-01T00:00:00Z", workspace_id=str(uuid.uuid4()))
    assert project["version"] == 1 and project["archived_at"] is None
    assert list_projects(client, ws_id, p["admin"]) == [project]


# ---------- input ----------

@pytest.mark.parametrize("override", [
    {"name": "x" * 120},
    {"name": "  " + "x" * 120 + "  "},  # the length is checked after trimming
    {"description": "x" * 2000},
    {"description": "Line one\nLine two"},
    {"key": "AB"},
    {"key": "A123456789"},
    {"key": "\tweb2\n"},
    {"start_date": "2026-12-31"},  # same day as the target
    {"start_date": "2020-01-01", "target_end_date": "2020-01-02"},  # in the past
    {"start_date": "2026-12-05", "target_end_date": "2026-12-06"},  # Saturday and Sunday
])
def test_valid_input(client, team, override):
    ws_id, p = team
    make_project(client, ws_id, p["admin"], **override)


def test_project_can_start_on_a_holiday(client, team):
    ws_id, p = team
    r = client.post(f"/api/workspaces/{ws_id}/holidays", json={"date": "2026-12-25", "name": "Christmas"},
                    headers=p["admin"].headers)
    assert r.status_code == 201
    make_project(client, ws_id, p["admin"], start_date="2026-12-25")


BAD_VALUES = {
    "name": ["", "   ", "x" * 121, "a\0b", None, 5],
    "description": ["x" * 2001, "a\0b", 5],
    "key": ["", " ", "W", "1WEB", "WE B", "WE-B", "WÉB", "A1234567890", None, 5, ["WEB"]],
    "start_date": ["", "soon", "2026-02-30", None],
    "target_end_date": ["", "soon", "2026-02-30", None],
}


@pytest.mark.parametrize("field", BAD_VALUES)
def test_invalid_input(client, team, field):
    ws_id, p = team
    for value in BAD_VALUES[field]:
        r = create_project(client, ws_id, p["admin"], **{field: value})
        assert r.status_code == 422, (value, r.status_code)
        assert {e["loc"][1] for e in r.json()["detail"]} == {field}, value
    assert saved_counts(ws_id) == (0, 0)


@pytest.mark.parametrize("field", ["name", "key", "start_date", "target_end_date"])
def test_required_fields(client, team, field):
    ws_id, p = team
    body = project_body()
    del body[field]
    assert client.post(project_url(ws_id), json=body, headers=p["admin"].headers).status_code == 422
    assert saved_counts(ws_id) == (0, 0)


def test_target_before_start_conflicts(client, team):
    ws_id, p = team
    r = create_project(client, ws_id, p["admin"], start_date="2026-12-02", target_end_date="2026-12-01")
    assert r.status_code == 409
    assert r.json()["detail"] == "The target end date can't be before the start date."
    assert saved_counts(ws_id) == (0, 0)


def test_badly_formed_ids_and_filter(client, team):
    ws_id, p = team
    h = p["admin"].headers
    assert client.get(project_url(ws_id, "nope"), headers=h).status_code == 422
    assert client.get(project_url("nope"), headers=h).status_code == 422
    assert client.get(project_url(ws_id), params={"archived": "maybe"}, headers=h).status_code == 422


# ---------- keys ----------

@ARCHIVED
def test_duplicate_key_conflicts(client, team, archived):
    ws_id, p = team
    first = make_project(client, ws_id, p["admin"])
    if archived:
        set_archived(first["id"])
    r = create_project(client, ws_id, p["admin"], name="Another", key="web")
    assert r.status_code == 409
    assert r.json()["detail"] == "Another project already uses this key. It may be archived."
    assert saved_counts(ws_id) == (1, 1)


def test_another_workspace_can_use_the_same_key(client, team):
    ws_id, p = team
    make_project(client, ws_id, p["admin"])
    make_project(client, make_workspace(client, p["admin"]), p["admin"])


# ---------- list and open ----------

@pytest.mark.parametrize("role", ["admin", "manager", "member", "viewer"])
def test_every_role_can_list_and_open(client, team, role):
    ws_id, p = team
    active = make_project(client, ws_id, p["admin"], key="ACT")
    old = make_project(client, ws_id, p["admin"], key="OLD")
    set_archived(old["id"])
    expected = {"can_manage": role == "admin"}

    assert list_projects(client, ws_id, p[role]) == [active | expected]
    assert list_projects(client, ws_id, p[role], archived=False) == [active | expected]
    assert get_project(client, ws_id, active["id"], p[role]) == active | expected

    opened = get_project(client, ws_id, old["id"], p[role])
    assert opened["archived_at"] is not None
    assert opened == old | expected | {"archived_at": opened["archived_at"]}
    assert list_projects(client, ws_id, p[role], archived=True) == [opened]


def test_empty_lists(client, team):
    ws_id, p = team
    assert list_projects(client, ws_id, p["viewer"]) == []
    assert list_projects(client, ws_id, p["viewer"], archived=True) == []


@ARCHIVED
def test_list_is_ordered_by_name_then_id(client, team, archived):
    ws_id, p = team
    names = {"ZEB": "Zebra", "SAME1": "Same", "SAME2": "Same", "SAME3": "Same", "SAME4": "Same", "APP": "Apple"}
    for key, name in names.items():
        project = make_project(client, ws_id, p["admin"], name=name, key=key)
        if archived:
            set_archived(project["id"])
    listed = list_projects(client, ws_id, p["viewer"], archived=archived)
    assert [x["name"] for x in listed] == ["Apple", "Same", "Same", "Same", "Same", "Zebra"]
    same = [x["id"] for x in listed[1:5]]
    assert same == sorted(same)


def test_saved_projected_end_date_is_returned(client, team):
    ws_id, p = team
    project = make_project(client, ws_id, p["admin"])
    set_project(project["id"], projected_end_date=date(2027, 1, 8))
    assert get_project(client, ws_id, project["id"], p["viewer"])["projected_end_date"] == "2027-01-08"


# ---------- managers and can_manage ----------

@ARCHIVED
def test_managers_and_can_manage(client, person, team, archived):
    """Each project shows only its own managers. Only they and admins can manage it."""
    ws_id, p = team
    amna, zara = person("Amna Ali"), person("Zara Zia")
    for manager in (zara, amna):
        join(client, ws_id, p["admin"], manager, "manager")
    both, one, none = (make_project(client, ws_id, p["admin"], name=name, key=name)["id"]
                       for name in ("ABOTH", "BONE", "CNONE"))
    for project_id, manager in ((both, zara), (both, amna), (one, zara)):
        add_manager(ws_id, project_id, manager)
    if archived:
        for project_id in (both, one, none):
            set_archived(project_id)

    def check(caller, expected):
        listed = list_projects(client, ws_id, caller, archived=archived)
        assert [x["id"] for x in listed] == [both, one, none]
        assert [x["can_manage"] for x in listed] == expected
        assert [get_project(client, ws_id, x["id"], caller) for x in listed] == listed
        return [x["managers"] for x in listed]

    amna_out = {"user_id": amna.id, "full_name": "Amna Ali"}
    zara_out = {"user_id": zara.id, "full_name": "Zara Zia"}
    assert check(p["admin"], [True, True, True]) == [[amna_out, zara_out], [zara_out], []]  # sorted by name
    check(zara, [True, True, False])
    check(amna, [True, False, False])
    for role in ("manager", "member", "viewer"):  # this manager isn't assigned to any of them
        check(p[role], [False, False, False])


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_leftover_assignment_gives_no_access(client, team, role):
    """An assignment can outlive the manager role. It must not count after that."""
    ws_id, p = team
    manager, manager_id = p["manager"], uuid.UUID(p["manager"].id)
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_manager(ws_id, project_id, manager)
    assert get_project(client, ws_id, project_id, manager)["can_manage"] is True

    with SessionLocal() as db:  # directly, so the app can't clear the assignment
        db.execute(update(Membership).where(Membership.workspace_id == uuid.UUID(ws_id),
                                            Membership.user_id == manager_id).values(role=role))
        db.commit()
        assert db.get(ProjectManager, (uuid.UUID(project_id), manager_id)) is not None
    project = get_project(client, ws_id, project_id, manager)
    assert project["managers"] == [] and project["can_manage"] is False
    assert list_projects(client, ws_id, manager) == [project]


def test_list_loads_all_managers_in_one_query(client, team):
    ws_id, p = team
    for i in range(3):
        add_manager(ws_id, make_project(client, ws_id, p["admin"], key=f"KEY{i}")["id"], p["manager"])
    queries = []

    def record(conn, cursor, statement, *args):
        if "project_managers" in statement:
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        listed = list_projects(client, ws_id, p["admin"])
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert [len(x["managers"]) for x in listed] == [1, 1, 1]
    assert len(queries) == 1


# ---------- access on every route ----------

def read_calls(ws_id, project_id):
    return [("GET", project_url(ws_id), None), ("GET", project_url(ws_id, project_id), None)]


def write_calls(ws_id):
    return [("POST", project_url(ws_id), project_body(key="NEW"))]


def test_every_route_requires_login(client, team):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    for method, path, body in read_calls(ws_id, project_id) + write_calls(ws_id):
        for headers in ({}, {"Authorization": "Bearer not-a-token"}):
            r = client.request(method, path, json=body, headers=headers)
            assert r.status_code == 401, (method, path, r.status_code)
    assert saved_counts(ws_id) == (1, 1)


def test_outsiders_get_404_on_every_route(client, person, team):
    ws_id, p = team
    outsider = person("Outsider")
    make_workspace(client, outsider)  # being an admin somewhere else doesn't help
    project_id = make_project(client, ws_id, p["admin"])["id"]
    for method, path, body in read_calls(ws_id, project_id) + write_calls(ws_id):
        r = client.request(method, path, json=body, headers=outsider.headers)
        assert r.status_code == 404, (method, path, r.status_code)
    assert saved_counts(ws_id) == (1, 1)


@pytest.mark.parametrize("role", ["manager", "member", "viewer"])
def test_only_admins_can_create(client, team, role):
    """Not even a manager who is assigned to a project."""
    ws_id, p = team
    add_manager(ws_id, make_project(client, ws_id, p["admin"])["id"], p["manager"])
    for method, path, body in write_calls(ws_id):
        r = client.request(method, path, json=body, headers=p[role].headers)
        assert r.status_code == 403, (method, path, r.status_code)
    assert saved_counts(ws_id) == (1, 1)


def test_project_from_another_workspace_is_not_found(client, team):
    """Even when the caller is an admin of both workspaces."""
    ws_id, p = team
    admin = p["admin"]
    other = make_workspace(client, admin)
    project_id = make_project(client, other, admin)["id"]
    r = client.get(project_url(ws_id, project_id), headers=admin.headers)
    assert r.status_code == 404 and r.json()["detail"] == "Project not found"
    assert list_projects(client, ws_id, admin) == []
    assert [x["id"] for x in list_projects(client, other, admin)] == [project_id]


def test_unknown_project_is_not_found(client, team):
    ws_id, p = team
    r = client.get(project_url(ws_id, uuid.uuid4()), headers=p["admin"].headers)
    assert r.status_code == 404 and r.json()["detail"] == "Project not found"


@ARCHIVED
def test_templates_are_hidden(client, team, archived):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    set_project(project_id, is_template=True)
    if archived:
        set_archived(project_id)
    assert client.get(project_url(ws_id, project_id), headers=p["admin"].headers).status_code == 404
    assert list_projects(client, ws_id, p["admin"]) == []
    assert list_projects(client, ws_id, p["admin"], archived=True) == []
