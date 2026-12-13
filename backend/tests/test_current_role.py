"""Nobody can finish a change with a role they've just lost, and membership locks never deadlock.

The first permission check reads the caller's role before any waiting. These tests change that
role after the check, while the request waits, so only the second check can catch it.
"""
import uuid
from dataclasses import dataclass
from datetime import date

import pytest
from sqlalchemy import delete, func, select, update

from app.comments import service as comments
from app.comments.schemas import CommentCreate, CommentUpdate
from app.db.models import (
    ActivityLog,
    Comment,
    CommentMention,
    Dependency,
    Holiday,
    Invitation,
    Membership,
    Project,
    ProjectMember,
    Task,
    User,
    Workspace,
)
from app.db.session import SessionLocal
from app.projects import service as projects
from app.projects.deps import get_managed_project
from app.projects.schemas import ProjectCreate, ProjectUpdate
from app.tasks import links
from app.tasks import service as tasks
from app.tasks.schemas import TaskCreate, TaskMove, TaskUpdate
from app.team import service as team_service
from app.team.schemas import InviteIn
from app.workspaces import service as workspaces
from app.workspaces.schemas import HolidayIn, WorkspaceUpdate
from tests.api_fixtures import (
    Person,
    add_person,
    add_task,
    change_member,
    comment_rows,
    comments_url,
    hold_project,
    invite,
    join,
    lock_member,
    make_comment,
    make_project,
    mention,
    overlap,
    person_url,
    project_body,
    project_url,
    race,
    role_sql,
    set_archived,
    set_role,
    tasks_url,
)

EMAIL = "new@acme-test.com"
# `lead` is a workspace member who manages both projects. `helper` is a workspace member and a
# member of the active project. For every other caller in these tests, the name is also their
# workspace role.
WORKSPACE_ROLES = {"lead": "member", "helper": "member"}
NEW_HOLIDAY = {"date": "2027-01-01", "name": "New Year"}
HELD = "2026-12-10"  # "don't start before", after the project start


@dataclass
class World:
    """A workspace where every write in WRITES can succeed."""

    ws_id: str
    people: dict[str, Person]
    project: str
    archived: str
    invite: str
    holiday: str
    task: str  # waits for `first`
    first: str
    spare: str  # no links
    comment: str  # by `helper`, on `task`


@pytest.fixture
def world(client, person, team):
    ws_id, p = team
    for name, role in (("boss", "admin"), ("spare", "manager"), ("lead", "member"), ("worker", "member"),
                       ("helper", "member")):
        p[name] = person(f"{name.title()} Person")
        join(client, ws_id, p["admin"], p[name], role)
    active, archived = (make_project(client, ws_id, p["admin"], key=key)["id"] for key in ("ACT", "OLD"))
    for project_id in (active, archived):
        for name in ("manager", "lead"):
            add_person(ws_id, project_id, p[name])
    for name in ("worker", "helper"):
        add_person(ws_id, active, p[name], "member")
    first = add_task(ws_id, active, p["worker"])
    task = add_task(ws_id, active, None)
    spare = add_task(ws_id, active, None)
    r = client.post(f"{tasks_url(ws_id, active, task)}/links", json={"predecessor_id": first},
                    headers=p["admin"].headers)
    assert r.status_code == 201, r.text
    set_archived(archived)
    pending = invite(client, ws_id, p["admin"], EMAIL, "viewer").json()["id"]
    holiday = client.post(f"/api/workspaces/{ws_id}/holidays", json={"date": "2026-12-25", "name": "Christmas"},
                          headers=p["admin"].headers).json()["id"]
    comment = make_comment(client, ws_id, active, task, p["helper"])["id"]
    return World(ws_id, p, active, archived, pending, holiday, task, first, spare, comment)


# ---------- every write ----------

PROJECT_WRITES = ["edit project", "archive project", "restore project"]
PEOPLE_WRITES = ["set person", "remove person"]
TASK_WRITES = ["create task", "edit task", "hold task", "move task", "delete task", "add link", "remove link"]
COMMENT_WRITES = ["create comment", "edit comment", "delete comment"]
INVITE_WRITES = ["create invite", "renew invite", "revoke invite"]
OTHER_WRITES = ["create project", "change role", "remove member", "edit settings", "add holiday", "delete holiday"]

# Writes that lock a project or invite before the caller's membership.
LOCKING_CASES = [*[(by, w) for by in ("admin", "manager", "lead") for w in PROJECT_WRITES + PEOPLE_WRITES],
                 *[(by, w) for by in ("admin", "manager", "helper") for w in TASK_WRITES],
                 # Only the author can edit a comment.
                 *[(by, w) for by in ("admin", "manager", "helper") for w in COMMENT_WRITES
                   if w != "edit comment" or by == "helper"],
                 *[(by, w) for by in ("admin", "manager") for w in INVITE_WRITES]]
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
        "set person": ("PUT", person_url(w.ws_id, w.project, p["spare"].id), {"role": "member"}),
        "remove person": ("DELETE", person_url(w.ws_id, w.project, p["worker"].id), None),
        "create task": ("POST", tasks_url(w.ws_id, w.project), {"title": "New"}),
        "edit task": ("PATCH", tasks_url(w.ws_id, w.project, w.task), {"version": 1, "title": "Changed"}),
        "hold task": ("PATCH", tasks_url(w.ws_id, w.project, w.spare), {"version": 1, "start_no_earlier_than": HELD}),
        "move task": ("POST", f"{tasks_url(w.ws_id, w.project, w.task)}/move", {"version": 1, "status": "done"}),
        "delete task": ("DELETE", tasks_url(w.ws_id, w.project, w.task), None),
        "add link": ("POST", f"{tasks_url(w.ws_id, w.project, w.spare)}/links", {"predecessor_id": w.task}),
        "remove link": ("DELETE", f"{tasks_url(w.ws_id, w.project, w.task)}/links/{w.first}", None),
        "create comment": ("POST", comments_url(w.ws_id, w.project, w.task), {"body": "New"}),
        "edit comment": ("PATCH", comments_url(w.ws_id, w.project, w.task, w.comment), {"body": "Changed"}),
        "delete comment": ("DELETE", comments_url(w.ws_id, w.project, w.task, w.comment), None),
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
    caller = db.get(Membership, (ws, actor.id))

    def managed(target):
        return get_managed_project(uuid.UUID(target), caller, db)

    match write:
        case "create project":
            projects.create_project(db, actor, ws, ProjectCreate(**project_body(key="NEW")))
        case "edit project":
            projects.update_project(db, actor, managed(w.project), ProjectUpdate(version=1, name="Changed"))
        case "archive project":
            projects.archive_project(db, actor, managed(w.project))
        case "restore project":
            projects.restore_project(db, actor, managed(w.archived))
        case "set person":
            projects.set_person_role(db, actor, caller, project_id, uuid.UUID(p["spare"].id), "member")
        case "remove person":
            projects.remove_person(db, actor, caller, project_id, uuid.UUID(p["worker"].id))
        case "create task":
            tasks.create_task(db, actor, caller, project_id, TaskCreate(title="New"))
        case "edit task":
            tasks.update_task(db, actor, caller, project_id, uuid.UUID(w.task), TaskUpdate(version=1, title="Changed"))
        case "hold task":  # a timeline drag: moves dates, so it locks every task
            tasks.update_task(db, actor, caller, project_id, uuid.UUID(w.spare),
                              TaskUpdate(version=1, start_no_earlier_than=date.fromisoformat(HELD)))
        case "move task":
            tasks.move_task(db, actor, caller, project_id, uuid.UUID(w.task), TaskMove(version=1, status="done"))
        case "delete task":
            tasks.delete_task(db, actor, caller, project_id, uuid.UUID(w.task))
        case "add link":
            links.add_link(db, actor, caller, project_id, uuid.UUID(w.spare), uuid.UUID(w.task))
        case "remove link":
            links.remove_link(db, actor, caller, project_id, uuid.UUID(w.task), uuid.UUID(w.first))
        case "create comment":
            comments.create_comment(db, actor, caller, project_id, uuid.UUID(w.task), CommentCreate(body="New"))
        case "edit comment":
            comments.update_comment(db, actor, caller, project_id, uuid.UUID(w.task), uuid.UUID(w.comment),
                                    CommentUpdate(body="Changed"))
        case "delete comment":
            comments.delete_comment(db, actor, caller, project_id, uuid.UUID(w.task), uuid.UUID(w.comment))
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
        hold_project(db, w.archived if write == "restore project" else w.project)


def saved_except(ws_id, p: Person):
    """Everything saved in the workspace, except this person's own membership and project roles."""
    rows = []
    with SessionLocal() as db:
        for model in (Workspace, Membership, Invitation, Holiday, Project, ProjectMember, Task, ActivityLog):
            table = model.__table__
            query = select(table).where((table.c.id if model is Workspace else table.c.workspace_id) == uuid.UUID(ws_id))
            if model in (Membership, ProjectMember):
                query = query.where(table.c.user_id != uuid.UUID(p.id))
            rows += [(table.name, repr(tuple(row))) for row in db.execute(query)]
        # Links, comments and their mentions have no workspace_id, so find them through a task.
        in_workspace = Task.workspace_id == uuid.UUID(ws_id)
        links_query = select(Dependency.__table__).join(Task, Task.id == Dependency.successor_id).where(in_workspace)
        rows += [("dependencies", repr(tuple(row))) for row in db.execute(links_query)]
        for query in (select(Comment.__table__).join(Task, Task.id == Comment.task_id).where(in_workspace),
                      select(CommentMention.__table__).join(Comment, Comment.id == CommentMention.comment_id)
                      .join(Task, Task.id == Comment.task_id).where(in_workspace)):
            rows += [("comments", repr(tuple(row))) for row in db.execute(query)]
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
            set_role(w.ws_id, by, WORKSPACE_ROLES.get(caller, caller))  # back to their first role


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
    *[("admin", write, None) for write in ("edit project", "set person", "create invite", "change role", "edit settings")],
    ("manager", "edit project", None),
    ("lead", "remove person", None),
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


@pytest.mark.parametrize(("new_role", "code"), [("member", 403), ("viewer", 403), (None, 404)])
@pytest.mark.parametrize("write", PROJECT_WRITES + PEOPLE_WRITES)
@pytest.mark.parametrize("caller", ["manager", "lead"])
def test_project_role_changes_while_waiting(client, world, caller, write, new_role, code):
    """Only their role in this project changes. None means they're removed from it."""
    by = world.people[caller]
    project_id = world.archived if write == "restore project" else world.project
    theirs = ProjectMember.project_id == uuid.UUID(project_id), ProjectMember.user_id == uuid.UUID(by.id)

    def change(db):
        hold_project(db, project_id)
        db.execute(delete(ProjectMember).where(*theirs) if new_role is None
                   else update(ProjectMember).where(*theirs).values(role=new_role))

    before = saved_except(world.ws_id, by)
    r = overlap(change, lambda: send(client, world, write, by))
    assert r.status_code == code, r.text
    assert saved_except(world.ws_id, by) == before


@pytest.mark.parametrize(("new_role", "code"), [("viewer", 403), (None, 404)])
@pytest.mark.parametrize("write", TASK_WRITES + COMMENT_WRITES)
def test_project_member_changes_while_waiting_to_change_tasks(client, world, write, new_role, code):
    by = world.people["helper"]
    theirs = ProjectMember.user_id == uuid.UUID(by.id)

    def change(db):
        hold_project(db, world.project)
        db.execute(delete(ProjectMember).where(theirs) if new_role is None
                   else update(ProjectMember).where(theirs).values(role=new_role))

    before = saved_except(world.ws_id, by)
    r = overlap(change, lambda: send(client, world, write, by))
    assert r.status_code == code, r.text
    assert saved_except(world.ws_id, by) == before


@pytest.mark.parametrize("change", ["project", "workspace"])
@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_mentioned_person_loses_access_while_waiting(client, world, method, change):
    """`worker` is removed from the project, or from the workspace, while the comment waits."""
    by, worker = world.people["helper"], world.people["worker"]

    def remove(db):
        if change == "project":
            hold_project(db, world.project)
            db.execute(delete(ProjectMember).where(ProjectMember.user_id == uuid.UUID(worker.id)))
        else:
            db.execute(role_sql(world.ws_id, worker, None))

    url = comments_url(world.ws_id, world.project, world.task, world.comment if method == "PATCH" else None)
    # Only the comments and the caller's log rows: removing `worker` also unassigns their task.
    before = comment_rows(world.task), logged_by(world.ws_id, by)
    r = overlap(remove, lambda: client.request(method, url, json={"body": f"Hi {mention(worker)}"},
                                               headers=by.headers))
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "You can only mention people who can see this project."
    assert (comment_rows(world.task), logged_by(world.ws_id, by)) == before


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
@pytest.mark.parametrize("write", PROJECT_WRITES + PEOPLE_WRITES + TASK_WRITES)
def test_admin_becomes_a_manager_while_waiting_for_a_project(client, world, write, assigned):
    """As a workspace manager, they can only change the project if they also manage it."""
    admin = world.people["admin"]

    def become_manager():
        set_role(world.ws_id, admin, "manager")
        if assigned:
            for project_id in (world.project, world.archived):
                add_person(world.ws_id, project_id, admin)

    before = saved_except(world.ws_id, admin)
    r = overlap(lambda db: lock_target(db, world, write), lambda: send(client, world, write, admin), become_manager)
    if assigned:
        codes = {"remove person": 204, "create task": 201, "delete task": 204, "add link": 201, "remove link": 204}
        assert r.status_code == codes.get(write, 200), r.text
        assert saved_except(world.ws_id, admin) != before
    else:
        assert r.status_code == 404 and r.json()["detail"] == "Project not found"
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
