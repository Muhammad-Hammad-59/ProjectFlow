"""Who can see and change each project, and lock_project() in app/projects/access.py."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, event, select

from app.db.models import Membership, Project, ProjectMember, User
from app.db.session import SessionLocal, engine
from app.projects import access, service
from app.projects.schemas import ProjectUpdate
from tests.api_fixtures import (
    Person,
    add_person,
    get_project,
    hold_project,
    join,
    list_projects,
    make_project,
    make_workspace,
    overlap,
    person_url,
    project_url,
    role_sql,
    saved_project,
    saved_roles,
    set_archived,
    set_project,
    set_role,
)

NOT_FOUND = "Project not found"
CANT_MANAGE = "Only admins and this project's managers can do this"
VIEWER = "Viewers can't make changes"
ARCHIVED = pytest.mark.parametrize("archived", [False, True], ids=["active", "archived"])
PROJECT_ROLES = ("manager", "member", "viewer")


def open_project(client, ws_id, project_id, by: Person):
    return client.get(project_url(ws_id, project_id), headers=by.headers)


def writes(ws_id, project_id, user_id):
    """Every write to an existing project. Archiving and restoring are valid at any time."""
    url, person = project_url(ws_id, project_id), person_url(ws_id, project_id, user_id)
    return [("PATCH", url, {"version": 1, "name": "Changed"}), ("POST", f"{url}/archive", None),
            ("POST", f"{url}/restore", None), ("PUT", person, {"role": "member"}), ("DELETE", person, None)]


def send_writes(client, ws_id, project_id, by: Person | None, user_id):
    """Send every write, and return each one's status code and message."""
    results = set()
    for method, url, body in writes(ws_id, project_id, user_id):
        r = client.request(method, url, json=body, headers=by.headers if by else {})
        results.add((r.status_code, r.json()["detail"] if r.content and r.status_code >= 400 else None))
    return results


def state(*project_ids):
    return [saved_project(i) for i in project_ids], saved_roles(*project_ids)


# ---------- effective_role ----------

@pytest.mark.parametrize(("workspace_role", "expected"), [
    ("admin", {None: "admin", "manager": "admin", "member": "admin", "viewer": "admin"}),
    ("manager", {None: None, "manager": "manager", "member": "member", "viewer": "viewer"}),
    ("member", {None: None, "manager": "manager", "member": "member", "viewer": "viewer"}),
    ("viewer", {None: None, "manager": "viewer", "member": "viewer", "viewer": "viewer"}),
])
def test_effective_role(workspace_role, expected):
    assert {role: access.effective_role(workspace_role, role) for role in expected} == expected


# ---------- one person, a different role in each project ----------

@ARCHIVED
@pytest.mark.parametrize("workspace_role", ["manager", "member"])
def test_each_project_uses_its_own_role(client, team, workspace_role, archived):
    """They manage A, are a member of B, a viewer in C, and can't see D."""
    ws_id, p = team
    admin, me, other = p["admin"], p[workspace_role], p["viewer"]
    a, b, c, d = (make_project(client, ws_id, admin, name=name, key=f"KEY{name}")["id"] for name in "ABCD")
    roles = dict(zip((a, b, c), PROJECT_ROLES, strict=True))
    for project_id, role in roles.items():
        add_person(ws_id, project_id, me, role)
    for project_id in (a, b, c, d):
        add_person(ws_id, project_id, other, "viewer")
        if archived:
            set_archived(project_id)

    listed = list_projects(client, ws_id, me, archived=archived)
    assert [(x["id"], x["my_role"], x["can_manage"]) for x in listed] == [
        (a, "manager", True), (b, "member", False), (c, "viewer", False)]
    assert list_projects(client, ws_id, me, archived=not archived) == []
    for x in listed:
        assert get_project(client, ws_id, x["id"], me) == x
        assert {q["user_id"]: q["role"] for q in x["people"]} == {me.id: roles[x["id"]], other.id: "viewer"}
    r = open_project(client, ws_id, d, me)
    assert r.status_code == 404 and r.json()["detail"] == NOT_FOUND

    # Only their role in that project counts, so managing A doesn't help in B, C or D.
    before = state(b, c, d)
    assert send_writes(client, ws_id, b, me, other.id) == {(403, CANT_MANAGE)}
    assert send_writes(client, ws_id, c, me, other.id) == {(403, CANT_MANAGE)}
    assert send_writes(client, ws_id, d, me, other.id) == {(404, NOT_FOUND)}
    assert state(b, c, d) == before
    assert client.post(f"{project_url(ws_id, a)}/restore", headers=me.headers).status_code == 200
    version = get_project(client, ws_id, a, me)["version"]
    r = client.patch(project_url(ws_id, a), json={"version": version, "name": "Changed"}, headers=me.headers)
    assert r.status_code == 200 and r.json()["my_role"] == "manager"


@ARCHIVED
def test_admins_see_and_manage_every_project_without_a_role(client, team, archived):
    ws_id, p = team
    ids = [make_project(client, ws_id, p["admin"], name=key, key=key)["id"] for key in ("ONE", "TWO")]
    add_person(ws_id, ids[0], p["member"], "member")
    if archived:
        for project_id in ids:
            set_archived(project_id)
    listed = list_projects(client, ws_id, p["admin"], archived=archived)
    assert [(x["id"], x["my_role"], x["can_manage"]) for x in listed] == [(i, "admin", True) for i in ids]
    assert [len(x["people"]) for x in listed] == [1, 0]  # admins aren't listed
    assert [get_project(client, ws_id, i, p["admin"]) for i in ids] == listed


@ARCHIVED
@pytest.mark.parametrize("role", ["manager", "member", "viewer"])
def test_nothing_is_visible_without_a_project_role(client, team, role, archived):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["member" if role != "member" else "manager"], "member")  # someone else
    if archived:
        set_archived(project_id)
    before = state(project_id)
    assert list_projects(client, ws_id, p[role], archived=archived) == []
    r = open_project(client, ws_id, project_id, p[role])
    assert r.status_code == 404 and r.json()["detail"] == NOT_FOUND
    expected = (403, VIEWER) if role == "viewer" else (404, NOT_FOUND)
    for target in (project_id, uuid.uuid4()):  # a real project and an unknown one look the same
        assert send_writes(client, ws_id, target, p[role], p["manager"].id) == {expected}
    assert state(project_id) == before


@ARCHIVED
@pytest.mark.parametrize("saved", PROJECT_ROLES)
def test_workspace_viewers_are_only_ever_viewers(client, team, saved, archived):
    """Even if an old saved role says more."""
    ws_id, p = team
    me = p["manager"]
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, me, saved)
    set_role(ws_id, me, "viewer")  # directly, so the app can't change their project role
    if archived:
        set_archived(project_id)
    assert saved_roles(project_id) == {(project_id, me.id): saved}
    before = state(project_id)
    project = get_project(client, ws_id, project_id, me)
    assert (project["my_role"], project["can_manage"]) == ("viewer", False)
    assert project["people"] == [{"user_id": me.id, "full_name": "Manager Person", "role": "viewer"}]
    assert list_projects(client, ws_id, me, archived=archived) == [project]
    assert send_writes(client, ws_id, project_id, me, p["member"].id) == {(403, VIEWER)}
    assert state(project_id) == before


def test_old_saved_role_does_not_list_an_admin(client, team):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p["manager"], "viewer")
    set_role(ws_id, p["manager"], "admin")
    project = get_project(client, ws_id, project_id, p["manager"])
    assert (project["people"], project["my_role"], project["can_manage"]) == ([], "admin", True)


def test_people_are_sorted_by_name_then_id(client, person, team):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    people = [person(name) for name in ("Zara Zia", "Same Name", "Amna Ali", "Same Name")]
    for someone in people:
        join(client, ws_id, p["admin"], someone, "member")
        add_person(ws_id, project_id, someone, "member")
    shown = get_project(client, ws_id, project_id, people[0])["people"]
    assert [x["full_name"] for x in shown] == ["Amna Ali", "Same Name", "Same Name", "Zara Zia"]
    assert [x["user_id"] for x in shown[1:3]] == sorted([people[1].id, people[3].id])


# ---------- templates, other workspaces and login ----------

def test_templates_and_other_workspaces_stay_hidden(client, team):
    """Even for admins of both workspaces, and people with a role in both projects."""
    ws_id, p = team
    admin, me = p["admin"], p["member"]
    other = make_workspace(client, admin)
    join(client, other, admin, me, "member")
    theirs = make_project(client, other, admin)["id"]
    template = make_project(client, ws_id, admin)["id"]
    add_person(other, theirs, me)
    add_person(ws_id, template, me)
    set_project(template, is_template=True)
    before = state(theirs, template)
    for by in (admin, me):
        assert list_projects(client, ws_id, by) == []
        for project_id in (theirs, template):
            assert open_project(client, ws_id, project_id, by).status_code == 404
            assert send_writes(client, ws_id, project_id, by, me.id) == {(404, NOT_FOUND)}
        assert [x["id"] for x in list_projects(client, other, by)] == [theirs]
    assert state(theirs, template) == before


def test_outsiders_and_no_login(client, person, team):
    ws_id, p = team
    outsider = person("Outsider")
    make_workspace(client, outsider)  # being an admin somewhere else doesn't help
    project_id = make_project(client, ws_id, p["admin"])["id"]
    before = state(project_id)
    assert open_project(client, ws_id, project_id, outsider).status_code == 404
    assert {code for code, _ in send_writes(client, ws_id, project_id, outsider, p["member"].id)} == {404}
    assert {code for code, _ in send_writes(client, ws_id, project_id, None, p["member"].id)} == {401}
    assert state(project_id) == before


# ---------- reading ----------

@pytest.mark.parametrize("role", ["admin", "member"])
def test_number_of_queries_does_not_grow(client, team, role):
    ws_id, p = team
    counts = []
    for total in (1, 4):
        for i in range(total):
            if total == 4 or i == 0:
                project_id = make_project(client, ws_id, p["admin"], key=f"KEY{total}{i}")["id"]
                add_person(ws_id, project_id, p["member"], "member")
                add_person(ws_id, project_id, p["manager"])
        queries = []

        def record(conn, cursor, statement, *args, queries=queries):
            queries.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            listed = list_projects(client, ws_id, p[role])
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert all(len(x["people"]) == 2 for x in listed)
        counts.append((len(listed), len(queries)))
    (few, few_queries), (many, many_queries) = counts
    assert (few, many) == (1, 5) and few_queries == many_queries


@ARCHIVED
@pytest.mark.parametrize("role", ["manager", "member", "viewer"])
def test_queries_hide_projects_without_help_from_the_output(client, team, role, archived):
    """The output also hides them, so the API tests alone can't prove that the queries do."""
    ws_id, p = team
    mine, hidden = (make_project(client, ws_id, p["admin"], key=key)["id"] for key in ("MINE", "HIDDEN"))
    add_person(ws_id, mine, p[role], "viewer")
    if archived:
        for project_id in (mine, hidden):
            set_archived(project_id)
    with SessionLocal() as db:
        caller = db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(p[role].id)))
        assert [str(x.id) for x in service.list_projects(db, caller, archived=archived)] == [mine]
        assert str(access.get_project(db, caller, uuid.UUID(mine)).id) == mine
        with pytest.raises(HTTPException) as e:
            access.get_project(db, caller, uuid.UUID(hidden))
        assert (e.value.status_code, e.value.detail) == (404, NOT_FOUND)


def test_access_lost_between_loading_and_output(client, team):
    """A list leaves the project out, and opening it is a 404. Neither is a 500."""
    ws_id, p = team
    kept, lost = (make_project(client, ws_id, p["admin"], key=key)["id"] for key in ("KEPT", "LOST"))
    for project_id in (kept, lost):
        add_person(ws_id, project_id, p["member"], "member")
    with SessionLocal() as db:
        caller = db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(p["member"].id)))
        projects = service.list_projects(db, caller, archived=False)
        assert len(projects) == 2
        with SessionLocal() as other:
            other.execute(delete(ProjectMember).where(ProjectMember.project_id == uuid.UUID(lost)))
            other.commit()
        assert [str(x.id) for x in service.to_out_list(db, caller, projects)] == [kept]
        with pytest.raises(HTTPException) as e:
            service.to_out(db, caller, next(x for x in projects if str(x.id) == lost))
        assert (e.value.status_code, e.value.detail) == (404, NOT_FOUND)


# ---------- lock_project ----------

def lock_as(ws_id, project_id, by: Person, allowed, also=()):
    """Call `lock_project()` like a route does: load the caller's membership first.
    Returns their project role, or the error's status code and message."""
    with SessionLocal() as db:
        db.connection()
        caller = db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(by.id)))
        try:
            return access.lock_project(db, caller, uuid.UUID(project_id), allowed=allowed,
                                       also=[uuid.UUID(x.id) for x in also]).role
        except HTTPException as e:
            return e.status_code, e.detail


@pytest.mark.parametrize("workspace_role", ["manager", "member"])
def test_allowed_roles(client, team, workspace_role):
    ws_id, p = team
    ids = {role: make_project(client, ws_id, p["admin"], key=f"K{role.upper()}")["id"] for role in PROJECT_ROLES}
    for role, project_id in ids.items():
        add_person(ws_id, project_id, p[workspace_role], role)
    results = {(allowed, role): lock_as(ws_id, project_id, p[workspace_role], rule)
               for allowed, rule in (("manage", access.MANAGE_PROJECT), ("tasks", access.EDIT_TASKS))
               for role, project_id in ids.items()}
    assert results == {
        ("manage", "manager"): "manager", ("manage", "member"): (403, CANT_MANAGE),
        ("manage", "viewer"): (403, CANT_MANAGE), ("tasks", "manager"): "manager",
        ("tasks", "member"): "member", ("tasks", "viewer"): (403, VIEWER),
    }
    for rule in (access.MANAGE_PROJECT, access.EDIT_TASKS):
        assert lock_as(ws_id, ids["viewer"], p["admin"], rule) == "admin"


@pytest.mark.parametrize("by", ["manager", "member"])
def test_people_who_cannot_see_a_project_never_wait_for_it(client, team, by):
    """They get a 404 at once, even while someone else holds the project."""
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    # `db` is last so it closes first: if a request waits, it can still finish and the test fails.
    with ThreadPoolExecutor(1) as pool, SessionLocal() as db:
        hold_project(db, project_id)
        r = pool.submit(lambda: client.post(f"{project_url(ws_id, project_id)}/archive", headers=p[by].headers))
        assert r.result(timeout=5).status_code == 404


@pytest.mark.parametrize(("change", "manage", "tasks"), [
    ("no project role", (404, NOT_FOUND), (404, NOT_FOUND)),
    ("project viewer", (403, CANT_MANAGE), (403, VIEWER)),
    ("project member", (403, CANT_MANAGE), "member"),
    ("workspace viewer", (403, VIEWER), (403, VIEWER)),
    ("workspace admin", "admin", "admin"),
    ("removed", (404, "Workspace not found"), (404, "Workspace not found")),
])
@pytest.mark.parametrize("rule", ["manage", "tasks"])
@pytest.mark.parametrize("by", ["manager", "member"])
def test_access_is_checked_again_after_waiting(client, team, by, rule, change, manage, tasks):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    add_person(ws_id, project_id, p[by])
    allowed = access.MANAGE_PROJECT if rule == "manage" else access.EDIT_TASKS

    def change_access(db):
        hold_project(db, project_id)
        kind, _, role = change.partition(" ")
        row = db.get(ProjectMember, (uuid.UUID(project_id), uuid.UUID(p[by].id)))
        if change == "no project role":
            db.delete(row)
        elif kind == "project":
            row.role = role
        else:
            db.execute(role_sql(ws_id, p[by], role or None))

    result = overlap(change_access, lambda: lock_as(ws_id, project_id, p[by], allowed))
    assert result == (manage if rule == "manage" else tasks)


def test_everyone_in_also_is_locked_and_returned(client, team):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"])["id"]
    ids = {name: uuid.UUID(x.id) for name, x in p.items()}
    ws = uuid.UUID(ws_id)
    with SessionLocal() as db, SessionLocal() as other:
        locked = access.lock_project(db, db.get(Membership, (ws, ids["admin"])), uuid.UUID(project_id),
                                     allowed=access.EDIT_TASKS, also=[ids["member"], ids["admin"], uuid.uuid4()])
        assert {i: m.role for i, m in locked.members.items()} == {ids["admin"]: "admin", ids["member"]: "member"}
        free = other.scalars(select(Membership.user_id).where(Membership.workspace_id == ws)
                             .with_for_update(skip_locked=True, key_share=True)).all()
        assert set(free) == {ids["manager"], ids["viewer"]}


def test_locking_a_project_reads_its_current_values(client, team):
    ws_id, p = team
    made = make_project(client, ws_id, p["admin"])
    project_id = uuid.UUID(made["id"])
    with SessionLocal() as db:
        caller = db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(p["admin"].id)))
        # Keep `loaded` in a variable: SQLAlchemy forgets objects nothing refers to.
        loaded = access.get_project(db, caller, project_id)
        r = client.patch(project_url(ws_id, project_id), json={"version": 1, "name": "New"},
                         headers=p["admin"].headers)
        assert r.status_code == 200
        assert loaded.version == 1  # still the old value
        locked = access.lock_project(db, caller, project_id, allowed=access.MANAGE_PROJECT).project
        assert locked is loaded and (locked.version, locked.name) == (2, "New")
        with pytest.raises(HTTPException) as e:
            service.update_project(db, db.get(User, uuid.UUID(p["admin"].id)), locked,
                                   ProjectUpdate(version=1, name="Not saved"))
    assert e.value.status_code == 409
    assert get_project(client, ws_id, project_id, p["admin"])["name"] == "New"


def test_project_lock_does_not_block_new_log_rows(client, team):
    """A log row's foreign key takes this lock on the project. FOR UPDATE would block it."""
    ws_id, p = team
    project_id = uuid.UUID(make_project(client, ws_id, p["admin"])["id"])
    with SessionLocal() as db, SessionLocal() as other:
        caller = db.get(Membership, (uuid.UUID(ws_id), uuid.UUID(p["admin"].id)))
        access.lock_project(db, caller, project_id, allowed=access.MANAGE_PROJECT)
        key_share = select(Project.id).where(Project.id == project_id).with_for_update(
            read=True, key_share=True, nowait=True)  # fails at once if it would have to wait
        assert other.scalar(key_share) == project_id
