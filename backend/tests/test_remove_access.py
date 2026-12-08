"""What happens to people's project roles and tasks when they lose access or become a viewer,
and changes at the same moment.

There are no task routes yet, so tasks are added directly and task writes use `lock_project()`.
"""
import uuid
from dataclasses import dataclass

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.db.models import ActivityLog, Membership, Task, User
from app.db.session import SessionLocal
from app.projects import access, service
from app.team import service as team_service
from tests.api_fixtures import (
    Person,
    add_person,
    add_task,
    change_member,
    get_project,
    join,
    list_projects,
    make_project,
    make_workspace,
    overlap,
    project_url,
    remove_person,
    role_changes,
    saved_project,
    saved_roles,
    saved_task,
    set_archived,
    set_person,
    set_role,
)

WORKSPACE_ROLES = ("admin", "manager", "member", "viewer")
PROJECT_ROLES = ("manager", "member", "viewer")


# ---------- helpers ----------

@dataclass
class World:
    ws_id: str
    admin: Person
    target: Person
    active: str  # target is a project manager
    archived: str  # target is a project member
    no_role: str  # target has no project role, but owns a task
    tasks: dict[str, str]  # the target's tasks in this workspace
    deleted: set[str]  # the names of the deleted ones
    other_tasks: list[str]  # someone else's task, and the target's task in another workspace
    other_projects: list[str]


@pytest.fixture
def world(client, person, team):
    ws_id, p = team
    admin, target = p["admin"], person("Target Person")
    join(client, ws_id, admin, target, "manager")
    active, archived, no_role = (make_project(client, ws_id, admin, key=key)["id"] for key in ("ACT", "OLD", "NONE"))
    add_person(ws_id, active, target, "manager")
    add_person(ws_id, archived, target, "member")
    add_person(ws_id, active, p["member"], "member")
    tasks = {
        "active": add_task(ws_id, active, target), "deleted": add_task(ws_id, active, target, deleted=True),
        "archived": add_task(ws_id, archived, target), "no role": add_task(ws_id, no_role, target),
    }
    other = make_workspace(client, admin)
    join(client, other, admin, target, "member")
    theirs = make_project(client, other, admin)["id"]
    add_person(other, theirs, target, "member")
    others = [add_task(ws_id, active, p["member"]), add_task(other, theirs, target)]
    set_archived(archived)
    return World(ws_id, admin, target, active, archived, no_role, tasks, {"deleted"}, others, [theirs])


def last_log_id():
    with SessionLocal() as db:
        return db.scalar(select(func.max(ActivityLog.id))) or 0


def logs_after(log_id, ws_id):
    with SessionLocal() as db:
        return list(db.scalars(select(ActivityLog).where(
            ActivityLog.id > log_id, ActivityLog.workspace_id == uuid.UUID(ws_id)).order_by(ActivityLog.id)))


def task_logs(logs):
    """{(task id, project id): changes}. Also checks that each task was logged only once."""
    found = [log for log in logs if log.entity_type == "task"]
    assert all(log.action == "updated" and log.task_id == log.entity_id for log in found)
    result = {(str(log.task_id), str(log.project_id)): log.changes for log in found}
    assert len(result) == len(found)
    return result


def owners(w: World):
    return {name: saved_task(task_id) for name, task_id in w.tasks.items()}


def roles(w: World, p: Person | None = None):
    """The person's saved role in the active, archived and no-role projects."""
    saved, p = saved_roles(w.active, w.archived, w.no_role), p or w.target
    return [saved.get((project_id, p.id)) for project_id in (w.active, w.archived, w.no_role)]


# ---------- workspace role changes and leaving ----------

@pytest.mark.parametrize("new", [*WORKSPACE_ROLES, None])
@pytest.mark.parametrize("old", WORKSPACE_ROLES)
def test_workspace_role_changes(client, world, team, old, new):
    """None means they leave. When `old` is admin or viewer, their project roles are leftovers."""
    w, member = world, team[1]["member"]
    set_role(w.ws_id, w.target, old)  # directly, so the app can't change their project roles or tasks
    rows = [saved_project(i)[0] for i in (w.active, w.archived, w.no_role)]
    theirs_before = saved_roles(*w.other_projects), [saved_task(t) for t in w.other_tasks]
    log_id = last_log_id()
    assert change_member(client, w.ws_id, w.admin, w.target, new).status_code == (204 if new is None else 200)

    changed = old != new
    if not changed or {old, new} == {"manager", "member"}:
        new_roles, cleared = ["manager", "member", None], False
    elif new == "admin":
        new_roles, cleared = [None, None, None], False
    elif new is None or old == "admin":
        new_roles, cleared = [None, None, None], True
    else:
        new_roles, cleared = ["viewer", "viewer", None], True

    assert roles(w) == new_roles
    assert owners(w) == dict.fromkeys(w.tasks, (None, 2) if cleared else (w.target.id, 1))
    logs = logs_after(log_id, w.ws_id)
    for project_id, before, after in zip((w.active, w.archived), ("manager", "member"), new_roles, strict=False):
        expected = [(w.admin.id, w.target.id, before, after)] if before != after else []
        assert role_changes(project_id) == expected
    projects = {"active": w.active, "archived": w.archived, "no role": w.no_role}
    assert task_logs(logs) == ({
        (w.tasks[name], project_id): {"owner_id": {"old": w.target.id, "new": None}}
        for name, project_id in projects.items()} if cleared else {})
    membership = [log for log in logs if log.entity_type == "membership"]
    assert len(membership) == changed
    assert all(str(log.actor_id) == w.admin.id for log in logs)
    request_ids = {log.request_id for log in logs}
    if new_roles == ["manager", "member", None]:  # nothing in their projects changed
        assert request_ids <= {None}
    else:
        assert len(request_ids) == 1 and None not in request_ids  # including the membership row

    # Everyone and everything else stays the same, including the projects' versions.
    assert [saved_project(i)[0] for i in (w.active, w.archived, w.no_role)] == rows
    assert (saved_roles(*w.other_projects), [saved_task(t) for t in w.other_tasks]) == theirs_before
    assert roles(w, member) == ["member", None, None]


@pytest.mark.parametrize("new", ["manager", "member"])
def test_old_project_roles_do_not_come_back(client, world, new):
    """After being a workspace viewer, they stay a viewer until someone changes their project role."""
    w = world
    for role in ("viewer", new):
        assert change_member(client, w.ws_id, w.admin, w.target, role).status_code == 200
    assert roles(w) == ["viewer", "viewer", None]
    assert get_project(client, w.ws_id, w.active, w.target)["my_role"] == "viewer"
    r = client.post(f"{project_url(w.ws_id, w.active)}/archive", headers=w.target.headers)
    assert r.status_code == 403
    assert set_person(client, w.ws_id, w.active, w.admin, w.target.id, "manager").status_code == 200
    assert get_project(client, w.ws_id, w.active, w.target)["my_role"] == "manager"
    assert all(owner is None for owner, _ in owners(w).values())


def test_rejoining_does_not_bring_anything_back(client, world):
    w = world
    assert change_member(client, w.ws_id, w.admin, w.target, None).status_code == 204
    join(client, w.ws_id, w.admin, w.target, "manager")
    assert list_projects(client, w.ws_id, w.target) == []
    assert roles(w) == [None, None, None]
    assert all(owner is None for owner, _ in owners(w).values())


@pytest.mark.parametrize("new", ["manager", "member", "viewer", None])
def test_last_admin_rule_undoes_everything(client, team, world, new):
    w = world
    set_role(w.ws_id, w.target, "admin")  # directly, so they keep their leftover project roles
    set_role(w.ws_id, w.admin, "member")
    before = roles(w), owners(w)
    log_id = last_log_id()
    r = change_member(client, w.ws_id, w.target, w.target, new)
    assert r.status_code == 409 and r.json()["detail"] == "Add another admin first."
    assert (roles(w), owners(w)) == before
    assert logs_after(log_id, w.ws_id) == []


# ---------- changes in one project ----------

@pytest.mark.parametrize("new", [*PROJECT_ROLES, None])
@pytest.mark.parametrize("old", [*PROJECT_ROLES, None])
def test_project_role_changes(client, world, old, new):
    """None means no role. Becoming a viewer or being removed unassigns their tasks in this project only."""
    w = world
    if old != "manager":
        assert remove_person(client, w.ws_id, w.active, w.admin, w.target.id).status_code == 204
        if old:
            add_person(w.ws_id, w.active, w.target, old)
        # Removing them unassigned their tasks here. Add more directly, so even a viewer or
        # someone with no role owns some.
        w.tasks |= {"active": add_task(w.ws_id, w.active, w.target),
                    "deleted": add_task(w.ws_id, w.active, w.target, deleted=True)}
    before, others = owners(w), [saved_task(t) for t in w.other_tasks]
    row, log_id = saved_project(w.active)[0], last_log_id()
    if new is None:
        r = remove_person(client, w.ws_id, w.active, w.admin, w.target.id)
        assert r.status_code == (404 if old is None else 204)
    else:
        r = set_person(client, w.ws_id, w.active, w.admin, w.target.id, new)
        assert r.status_code == 200

    cleared = old != new and new in ("viewer", None)
    assert roles(w) == [new, "member", None]
    assert owners(w) == before | (dict.fromkeys(("active", "deleted"), (None, 2)) if cleared else {})
    logs = logs_after(log_id, w.ws_id)
    assert task_logs(logs) == (
        {(w.tasks["active"], w.active): {"owner_id": {"old": w.target.id, "new": None}}} if cleared else {})
    assert len(logs) == (old != new) + cleared
    assert len({log.request_id for log in logs}) == (old != new)
    assert None not in {log.request_id for log in logs}
    assert saved_project(w.active)[0] == row
    assert [saved_task(t) for t in w.other_tasks] == others


def test_removing_an_admins_leftover_role_keeps_their_tasks(client, world):
    w = world
    set_role(w.ws_id, w.target, "admin")
    before = roles(w), owners(w)
    assert remove_person(client, w.ws_id, w.active, w.admin, w.target.id).status_code == 404
    assert (roles(w), owners(w)) == before


# ---------- changes at the same moment ----------

WORKSPACE_CHANGES = pytest.mark.parametrize("workspace_change", ["admin", "member", "viewer", None])
PROJECT_CHANGES = pytest.mark.parametrize("project_change", ["member", "viewer", None])


def change_workspace_in(db, w: World, by: Person, role):
    """The same change as `change_member()`, but not committed."""
    args = db, db.get(User, uuid.UUID(by.id)), uuid.UUID(w.ws_id), uuid.UUID(w.target.id)
    if role is None:
        team_service.remove_member(*args)
    else:
        team_service.change_role(*args, role)


def change_project_in(db, w: World, by: Person, role):
    """The same change as `change_project()`, but not committed."""
    actor = db.get(User, uuid.UUID(by.id))
    caller = db.get(Membership, (uuid.UUID(w.ws_id), actor.id))
    args = db, actor, caller, uuid.UUID(w.active), uuid.UUID(w.target.id)
    if role is None:
        service.remove_person(*args)
    else:
        service.set_person_role(*args, role)


def change_project(client, w: World, by: Person, role):
    if role is None:
        return remove_person(client, w.ws_id, w.active, by, w.target.id)
    return set_person(client, w.ws_id, w.active, by, w.target.id, role)


def check_consistent(w: World, expected_role):
    """Their saved role is right, and the log has no gaps or repeats. Tasks in the active
    project have an owner only if that person may still own them, and each was changed once."""
    assert roles(w)[0] == expected_role
    history = [(old, new) for _, user_id, old, new in role_changes(w.active) if user_id == w.target.id]
    steps = ["manager", *[new for _, new in history]]
    assert [old for old, _ in history] == steps[:-1] and steps[-1] == expected_role
    with SessionLocal() as db:
        membership = db.get(Membership, (uuid.UUID(w.ws_id), uuid.UUID(w.target.id)))
        role = access.effective_role(membership.role, expected_role) if membership else None
        logged = db.scalar(select(func.count()).select_from(ActivityLog).where(
            ActivityLog.task_id == uuid.UUID(w.tasks["active"])))
    owner, version = saved_task(w.tasks["active"])
    if role not in access.EDIT_TASKS.roles:
        assert owner is None
    assert (version, logged) == ((2, 1) if owner is None else (1, 0))


@PROJECT_CHANGES
@WORKSPACE_CHANGES
def test_workspace_change_then_project_change(client, two_admins, world, workspace_change, project_change):
    """Two different admins, so the changes only meet at the target's membership."""
    w, (_, a, b) = world, two_admins
    r = overlap(lambda db: change_workspace_in(db, w, a, workspace_change),
                lambda: change_project(client, w, b, project_change))
    if workspace_change in ("admin", None):
        expected = None
        if project_change is None or workspace_change is None:
            code = 404
        else:
            code = 409
    elif workspace_change == "viewer" and project_change == "member":
        expected, code = "viewer", 409
    else:
        expected, code = project_change, 204 if project_change is None else 200
    assert r.status_code == code, r.text
    check_consistent(w, expected)


@PROJECT_CHANGES
@WORKSPACE_CHANGES
def test_project_change_then_workspace_change(client, two_admins, world, workspace_change, project_change):
    w, (_, a, b) = world, two_admins
    r = overlap(lambda db: change_project_in(db, w, a, project_change),
                lambda: change_member(client, w.ws_id, b, w.target, workspace_change))
    assert r.status_code == (204 if workspace_change is None else 200), r.text
    if workspace_change in ("admin", None):
        expected = None
    elif workspace_change == "viewer":
        expected = project_change and "viewer"
    else:
        expected = project_change
    check_consistent(w, expected)


# How the target loses their tasks: ("workspace", new role) or ("project", new role).
LOSE_TASKS = pytest.mark.parametrize(
    "change", [("workspace", "viewer"), ("workspace", None), ("project", "viewer"), ("project", None)],
    ids=["workspace viewer", "leaves", "project viewer", "removed from project"])


def lose_tasks(client, w: World, by: Person, change):
    kind, role = change
    if kind == "workspace":
        return change_member(client, w.ws_id, by, w.target, role)
    return change_project(client, w, by, role)


def lose_tasks_in(db, w: World, by: Person, change):
    kind, role = change
    (change_workspace_in if kind == "workspace" else change_project_in)(db, w, by, role)


def own_task(db, w: World, by: Person, task_id):
    """Make the target a task's owner, with the same locks and check as the task routes will use.
    Returns True, the error's status code, or False if they can't own tasks here."""
    ws, target = uuid.UUID(w.ws_id), uuid.UUID(w.target.id)
    db.connection()
    caller = db.get(Membership, (ws, uuid.UUID(by.id)))
    try:
        locked = access.lock_project(db, caller, uuid.UUID(w.active), allowed=access.EDIT_TASKS, also=[target])
    except HTTPException as e:
        return e.status_code
    member = locked.members.get(target)
    role = member and access.effective_role(member.role, access.saved_role(db, uuid.UUID(w.active), target))
    if role not in access.EDIT_TASKS.roles:
        return False
    db.get(Task, uuid.UUID(task_id), with_for_update={"key_share": True}, populate_existing=True).owner_id = target
    db.flush()
    return True


def own_task_now(w: World, by: Person, task_id):
    with SessionLocal() as db:
        result = own_task(db, w, by, task_id)
        db.commit()
        return result


@LOSE_TASKS
def test_made_an_owner_first(client, two_admins, world, change):
    """The new task is unassigned too."""
    w, (_, a, b) = world, two_admins
    task_id = add_task(w.ws_id, w.active, None)
    r = overlap(lambda db: own_task(db, w, a, task_id), lambda: lose_tasks(client, w, b, change))
    assert r.status_code in (200, 204), r.text
    assert saved_task(task_id) == (None, 3)  # owner set, then cleared


@LOSE_TASKS
def test_loses_their_tasks_first(client, two_admins, world, change):
    """They can't be made an owner after that."""
    w, (_, a, b) = world, two_admins
    task_id = add_task(w.ws_id, w.active, None)
    assert overlap(lambda db: lose_tasks_in(db, w, a, change), lambda: own_task_now(w, b, task_id)) is False
    assert saved_task(task_id) == (None, 1)


def two_tasks(w: World):
    """Two more of the target's tasks. The higher id is saved first, so without sorting the
    database would probably lock it first."""
    low, high = sorted(str(uuid.uuid4()) for _ in range(2))
    for task_id in (high, low):
        add_task(w.ws_id, w.active, w.target, task_id=task_id)
    return low, high


def lock_task(db, task_id):
    return db.scalar(select(Task).where(Task.id == uuid.UUID(task_id))
                     .with_for_update(key_share=True).execution_options(populate_existing=True))


@LOSE_TASKS
def test_tasks_are_locked_in_id_order(client, team, world, change):
    """Another change locks the lower task, then the higher one. If this locked the higher one
    first, each would wait for the other."""
    w = world
    # Only these two, so nothing else decides the order.
    with SessionLocal() as db:
        for task_id in w.tasks.values():
            db.get(Task, uuid.UUID(task_id)).owner_id = None
        db.commit()
    low, high = two_tasks(w)
    other = {}

    def hold(db):
        other["db"] = db
        lock_task(db, low)

    def lock_the_other():
        lock_task(other["db"], high).title = "Changed"
        other["db"].flush()

    r = overlap(hold, lambda: lose_tasks(client, w, w.admin, change), lock_the_other)
    assert r.status_code in (200, 204), r.text
    assert (saved_task(low), saved_task(high)) == ((None, 2), (None, 3))


@LOSE_TASKS
def test_task_changes_wait_for_lost_access(client, team, world, change):
    """The other order: the task change waits, then sees that the owner is gone."""
    w = world
    low, high = two_tasks(w)

    def read_owners():
        with SessionLocal() as db:
            return [lock_task(db, task_id).owner_id for task_id in (low, high)]

    assert overlap(lambda db: lose_tasks_in(db, w, w.admin, change), read_owners) == [None, None]


@LOSE_TASKS
def test_task_gets_a_new_owner_first(client, team, world, change):
    """Losing access must not clear a new owner."""
    w, member = world, team[1]["member"]
    task_id, log_id = w.tasks["active"], last_log_id()

    def reassign(db):
        lock_task(db, task_id).owner_id = uuid.UUID(member.id)

    r = overlap(reassign, lambda: lose_tasks(client, w, w.admin, change))
    assert r.status_code in (200, 204), r.text
    assert saved_task(task_id) == (member.id, 2)
    assert (task_id, w.active) not in task_logs(logs_after(log_id, w.ws_id))
