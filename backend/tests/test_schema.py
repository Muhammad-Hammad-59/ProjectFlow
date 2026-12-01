"""Integrity tests for the database schema. They run against the test database
(TEST_DATABASE_URL, set up in conftest.py) after `alembic upgrade head`.
"""
import os
import threading
import time
import uuid

import psycopg
import pytest
from sqlalchemy.engine import make_url

DSN = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture
def db():
    conn = psycopg.connect(DSN)
    yield conn
    conn.rollback()
    conn.close()


def one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()


def make_user(conn, name="Sara"):
    return one(conn, "INSERT INTO users (email, password_hash, full_name) VALUES (%s, 'x', %s) RETURNING id",
               f"{uuid.uuid4().hex[:8]}@acme.test", name)[0]


def make_workspace(conn, admin):
    ws = one(conn, "INSERT INTO workspaces (name, slug, created_by) VALUES ('Acme', %s, %s) RETURNING id",
             "acme-" + uuid.uuid4().hex[:8], admin)[0]
    conn.execute("INSERT INTO memberships (workspace_id, user_id, role) VALUES (%s, %s, 'admin')", (ws, admin))
    return ws


def make_project(conn, ws, key="WEB"):
    return one(conn, """INSERT INTO projects (workspace_id, key, name, start_date, target_end_date)
                        VALUES (%s, %s, 'Website', '2026-11-16', '2026-12-31') RETURNING id""", ws, key)[0]


def make_task(conn, ws, project, title, **cols):
    num = one(conn, "UPDATE projects SET next_task_number = next_task_number + 1 WHERE id = %s "
                    "RETURNING next_task_number - 1", project)[0]
    fields = {"workspace_id": ws, "project_id": project, "number": num, "title": title, "position": f"a{num}"}
    fields.update(cols)
    names = ", ".join(fields)
    marks = ", ".join(["%s"] * len(fields))
    return one(conn, f"INSERT INTO tasks ({names}) VALUES ({marks}) RETURNING id", *fields.values())[0]


def link(conn, project, a, b):
    conn.execute("INSERT INTO dependencies (project_id, predecessor_id, successor_id) VALUES (%s, %s, %s)",
                 (project, a, b))


def finish_once_blocked(watcher, first, second, change, before_commit=None):
    """`first` has made a change but not committed it. Run `change` on `second` in a thread,
    and commit `first` only once PostgreSQL says `second` is waiting for it.
    Returns "ok", or the constraint name (or error code) that stopped `second`.
    """
    result = []

    def run():
        try:
            change(second)
            second.commit()
            result.append("ok")
        except psycopg.Error as e:
            second.rollback()
            result.append(e.diag.constraint_name or e.sqlstate)

    worker = threading.Thread(target=run)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not one(watcher, "SELECT %s = ANY(pg_blocking_pids(%s))",
                      first.info.backend_pid, second.info.backend_pid)[0]:
            assert not result and time.monotonic() < deadline, f"the second change did not wait: {result}"
            time.sleep(0.02)
        if before_commit:
            before_commit(first)
        first.commit()
        worker.join(timeout=10)
        assert result, "the second change never finished"
        return result[0]
    finally:
        first.rollback()  # does nothing after a commit; if the test failed, it lets the worker finish
        worker.join(timeout=10)


@pytest.fixture
def world(db):
    admin = make_user(db)
    ws = make_workspace(db, admin)
    project = make_project(db, ws)
    return db, admin, ws, project


# ---------- dependencies ----------

def test_loop_is_rejected_and_named(world):
    db, _, ws, p = world
    design, build, test = (make_task(db, ws, p, t) for t in ("Design", "Build", "Test"))
    link(db, p, design, build)
    link(db, p, build, test)
    with pytest.raises(psycopg.errors.CheckViolation) as err:
        link(db, p, test, design)
    assert err.value.diag.constraint_name == "dependencies_no_cycle"
    path = err.value.diag.message_detail.split(" -> ")
    assert path == [str(test), str(design), str(build), str(test)]


def test_self_link_rejected(world):
    db, _, ws, p = world
    a = make_task(db, ws, p, "A")
    with pytest.raises(psycopg.errors.CheckViolation):
        link(db, p, a, a)


def test_duplicate_link_rejected(world):
    db, _, ws, p = world
    a, b = make_task(db, ws, p, "A"), make_task(db, ws, p, "B")
    link(db, p, a, b)
    with pytest.raises(psycopg.errors.UniqueViolation):
        link(db, p, a, b)


def test_link_across_projects_rejected(world):
    db, _, ws, p = world
    other = make_project(db, ws, "APP")
    a, b = make_task(db, ws, p, "A"), make_task(db, ws, other, "B")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        link(db, p, a, b)


def test_diamond_is_allowed(world):
    db, _, ws, p = world
    d, b, docs, t = (make_task(db, ws, p, x) for x in ("Design", "Build", "Docs", "Test"))
    for a, z in ((d, b), (d, docs), (b, t), (docs, t)):
        link(db, p, a, z)
    assert one(db, "SELECT count(*) FROM dependencies WHERE project_id = %s", p)[0] == 4


def test_concurrent_opposite_links_cannot_both_commit():
    setup = psycopg.connect(DSN, autocommit=True)
    admin = make_user(setup)
    ws = make_workspace(setup, admin)
    p = make_project(setup, ws, "RACE")
    a, b = make_task(setup, ws, p, "A"), make_task(setup, ws, p, "B")
    results, barrier = [], threading.Barrier(2)

    def worker(x, y):
        conn = psycopg.connect(DSN)
        try:
            barrier.wait()
            link(conn, p, x, y)
            conn.commit()
            results.append("ok")
        except psycopg.errors.CheckViolation:
            conn.rollback()
            results.append("loop")
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=pair) for pair in ((a, b), (b, a))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["loop", "ok"]
    setup.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
    setup.execute("DELETE FROM users WHERE id = %s", (admin,))
    setup.close()


# ---------- tasks ----------

def test_owner_must_be_member(world):
    db, _, ws, p = world
    stranger = make_user(db, "Stranger")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        make_task(db, ws, p, "A", owner_id=stranger)


def test_removing_member_unassigns_tasks(world):
    db, _, ws, p = world
    ali = make_user(db, "Ali")
    db.execute("INSERT INTO memberships (workspace_id, user_id, role) VALUES (%s, %s, 'member')", (ws, ali))
    t = make_task(db, ws, p, "A", owner_id=ali)
    db.execute("DELETE FROM memberships WHERE workspace_id = %s AND user_id = %s", (ws, ali))
    owner_id, workspace_id = one(db, "SELECT owner_id, workspace_id FROM tasks WHERE id = %s", t)
    assert owner_id is None and workspace_id == ws


def test_task_cannot_point_at_other_workspace_project(world):
    db, admin, _ws, p = world
    ws2 = make_workspace(db, admin)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        make_task(db, ws2, p, "A")


def test_subtasks_one_level_only(world):
    db, _, ws, p = world
    parent = make_task(db, ws, p, "Parent")
    child = make_task(db, ws, p, "Child", parent_id=parent)
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        make_task(db, ws, p, "Grandchild", parent_id=child)
    other = make_task(db, ws, p, "Other")
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE tasks SET parent_id = %s WHERE id = %s", (other, parent))


def test_done_requires_completed_at(world):
    db, _, ws, p = world
    t = make_task(db, ws, p, "A")
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (t,))


def test_milestone_has_no_estimate(world):
    db, _, ws, p = world
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        make_task(db, ws, p, "Launch", kind="milestone", estimate=2)
    make_task(db, ws, p, "Launch", kind="milestone")


def test_task_numbers_are_unique_and_sequential(world):
    db, _, ws, p = world
    ids = [make_task(db, ws, p, f"T{i}") for i in range(3)]
    nums = [one(db, "SELECT number FROM tasks WHERE id = %s", i)[0] for i in ids]
    assert nums == [1, 2, 3]


def test_updated_at_moves(world):
    db, admin, ws, p = world
    t = make_task(db, ws, p, "A")
    before = one(db, "SELECT updated_at FROM tasks WHERE id = %s", t)[0]
    db.commit()  # now() is fixed inside one transaction
    db.execute("UPDATE tasks SET title = 'B' WHERE id = %s", (t,))
    after = one(db, "SELECT updated_at FROM tasks WHERE id = %s", t)[0]
    assert after > before
    db.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
    db.execute("DELETE FROM users WHERE id = %s", (admin,))
    db.commit()


# ---------- workspace ----------

DEMOTE = "UPDATE memberships SET role = 'member' WHERE workspace_id = %s AND user_id = %s"
REMOVE = "DELETE FROM memberships WHERE workspace_id = %s AND user_id = %s"


def add_member(conn, ws, user, role):
    conn.execute("INSERT INTO memberships (workspace_id, user_id, role) VALUES (%s, %s, %s)", (ws, user, role))


def add_invite(conn, ws, role):
    key = uuid.uuid4().hex
    conn.execute("INSERT INTO invitations (workspace_id, email, role, token_hash, expires_at) "
                 "VALUES (%s, %s, %s, %s, now() + interval '7 days')", (ws, f"{key}@acme.test", role, key))


@pytest.mark.parametrize("role", ["admin", "manager", "member", "viewer"])
def test_valid_roles_are_accepted(world, role):
    db, _, ws, _ = world
    add_member(db, ws, make_user(db, "Omar"), role)
    add_invite(db, ws, role)


def test_owner_role_is_rejected_for_members(world):
    db, _, ws, _ = world
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        add_member(db, ws, make_user(db, "Omar"), "owner")
    assert e.value.diag.constraint_name == "memberships_role_valid"


def test_owner_role_is_rejected_for_invites(world):
    db, _, ws, _ = world
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        add_invite(db, ws, "owner")
    assert e.value.diag.constraint_name == "invitations_role_valid"


@pytest.mark.parametrize("change", [DEMOTE, REMOVE], ids=["demote", "remove"])
def test_last_admin_cannot_leave_or_be_demoted(world, change):
    db, admin, ws, _ = world
    add_member(db, ws, make_user(db, "Omar"), "manager")  # a manager doesn't count as an admin
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        db.execute(change, (ws, admin))
    assert e.value.diag.constraint_name == "memberships_last_admin"


@pytest.mark.parametrize("change", [DEMOTE, REMOVE], ids=["demote", "remove"])
def test_admin_can_leave_or_be_demoted_when_another_admin_exists(world, change):
    db, admin, ws, _ = world
    add_member(db, ws, make_user(db, "Omar"), "admin")
    db.execute(change, (ws, admin))


@pytest.mark.parametrize(("first_change", "second_change"), [
    (DEMOTE, DEMOTE), (REMOVE, REMOVE), (DEMOTE, REMOVE), (REMOVE, DEMOTE),
], ids=["demote-demote", "remove-remove", "demote-remove", "remove-demote"])
def test_two_admins_cannot_both_go_at_once(first_change, second_change):
    """Each connection removes a different admin; the second must wait, then be refused."""
    setup = psycopg.connect(DSN, autocommit=True)
    first, second = psycopg.connect(DSN), psycopg.connect(DSN)
    a, b = make_user(setup), make_user(setup, "Omar")
    ws = make_workspace(setup, a)
    add_member(setup, ws, b, "admin")
    try:
        first.execute(first_change, (ws, a))  # not committed yet
        result = finish_once_blocked(setup, first, second, lambda conn: conn.execute(second_change, (ws, b)))
        assert result == "memberships_last_admin"
        admins = setup.execute("SELECT user_id FROM memberships WHERE workspace_id = %s AND role = 'admin'",
                               (ws,)).fetchall()
        assert admins == [(b,)]
    finally:
        first.close()
        second.close()
        # Also proves a whole workspace, last admin included, can still be deleted.
        setup.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
        setup.execute("DELETE FROM users WHERE id IN (%s, %s)", (a, b))
        setup.close()


def test_deleting_workspace_cascades(world):
    db, _, ws, p = world
    a, b = make_task(db, ws, p, "A"), make_task(db, ws, p, "B")
    link(db, p, a, b)
    db.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
    assert one(db, "SELECT count(*) FROM tasks WHERE project_id = %s", p)[0] == 0


def test_one_open_invitation_per_email(world):
    db, admin, ws, _ = world
    sql = """INSERT INTO invitations (workspace_id, email, role, token_hash, invited_by, expires_at)
             VALUES (%s, 'ali@acme.test', 'member', %s, %s, now() + interval '7 days')"""
    db.execute(sql, (ws, "t1", admin))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(sql, (ws, "t2", admin))


def test_bad_working_days_rejected(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO workspaces (name, slug, working_days) VALUES ('X', 'x-bad', '{1,8}')")


# ---------- project managers ----------

def make_member(conn, ws, role, name="Omar"):
    user = make_user(conn, name)
    add_member(conn, ws, user, role)
    return user


def assign(conn, ws, project, user):
    conn.execute("INSERT INTO project_managers (workspace_id, project_id, user_id) VALUES (%s, %s, %s)",
                 (ws, project, user))


def managers(conn, project):
    rows = conn.execute("SELECT user_id FROM project_managers WHERE project_id = %s", (project,)).fetchall()
    return {user for (user,) in rows}


def test_projects_and_managers_can_have_several_of_each_other(world):
    db, _, ws, web = world
    app = make_project(db, ws, "APP")
    a, b = make_member(db, ws, "manager"), make_member(db, ws, "manager", "Ali")
    for project, user in ((web, a), (web, b), (app, a)):
        assign(db, ws, project, user)
    assert managers(db, web) == {a, b}
    assert managers(db, app) == {a}


def test_same_manager_cannot_be_assigned_twice(world):
    db, _, ws, p = world
    user = make_member(db, ws, "manager")
    assign(db, ws, p, user)
    with pytest.raises(psycopg.errors.UniqueViolation) as e:
        assign(db, ws, p, user)
    assert e.value.diag.constraint_name == "project_managers_pkey"


@pytest.mark.parametrize("role", ["admin", "member", "viewer"])
def test_only_managers_can_be_assigned(world, role):
    db, _, ws, p = world
    user = make_member(db, ws, role)
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        assign(db, ws, p, user)
    assert e.value.diag.constraint_name == "project_managers_role"


@pytest.mark.parametrize("elsewhere", [False, True], ids=["no workspace", "manager in another workspace"])
def test_people_outside_the_workspace_cannot_be_assigned(world, elsewhere):
    """The trigger runs before the foreign keys are checked, so its error is the one raised."""
    db, admin, ws, p = world
    user = make_user(db, "Omar")
    if elsewhere:
        add_member(db, make_workspace(db, admin), user, "manager")
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        assign(db, ws, p, user)
    assert e.value.diag.constraint_name == "project_managers_role"


def test_assignment_cannot_be_changed_to_a_non_manager(world):
    db, _, ws, p = world
    assign(db, ws, p, make_member(db, ws, "manager"))
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        db.execute("UPDATE project_managers SET user_id = %s WHERE project_id = %s",
                   (make_member(db, ws, "member", "Ali"), p))
    assert e.value.diag.constraint_name == "project_managers_role"


def test_project_from_another_workspace_is_rejected(world):
    db, admin, ws, _ = world
    other_project = make_project(db, make_workspace(db, admin))
    user = make_member(db, ws, "manager")
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as e:
        assign(db, ws, other_project, user)
    assert e.value.diag.constraint_name == "project_managers_project_fkey"


def test_member_foreign_key_works_without_the_trigger(world):
    db, _, ws, p = world
    user = make_user(db, "Omar")
    # Undone when the `db` fixture rolls back.
    db.execute("ALTER TABLE project_managers DISABLE TRIGGER project_managers_require_role")
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as e:
        assign(db, ws, p, user)
    assert e.value.diag.constraint_name == "project_managers_member_fkey"


@pytest.mark.parametrize("deleted", ["project", "workspace"])
def test_deleting_project_or_workspace_deletes_assignments(world, deleted):
    db, _, ws, p = world
    assign(db, ws, p, make_member(db, ws, "manager"))
    if deleted == "project":
        db.execute("DELETE FROM projects WHERE id = %s", (p,))
    else:
        db.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
    assert managers(db, p) == set()


@pytest.mark.parametrize("deleted", ["membership", "user"])
def test_losing_a_manager_keeps_the_project_and_its_other_managers(world, deleted):
    db, _, ws, p = world
    leaving, staying = make_member(db, ws, "manager"), make_member(db, ws, "manager", "Ali")
    assign(db, ws, p, leaving)
    assign(db, ws, p, staying)
    if deleted == "membership":
        db.execute(REMOVE, (ws, leaving))
    else:
        db.execute("DELETE FROM users WHERE id = %s", (leaving,))
    assert managers(db, p) == {staying}
    assert one(db, "SELECT count(*) FROM projects WHERE id = %s", p)[0] == 1


# ---------- project managers: changes at the same moment ----------

# The lock the projects service will use. FOR UPDATE could deadlock with a role
# change (see test_assigning_and_demoting_do_not_deadlock).
LOCK_PROJECT = "SELECT 1 FROM projects WHERE id = %s FOR NO KEY UPDATE"


def lock_and_assign(conn, ws, project, user):
    conn.execute(LOCK_PROJECT, (project,))
    assign(conn, ws, project, user)


def demote(conn, ws, user):
    """The order the team service will use: lock the membership, clear its assignments, change the role."""
    conn.execute("SELECT 1 FROM memberships WHERE workspace_id = %s AND user_id = %s FOR NO KEY UPDATE", (ws, user))
    conn.execute("DELETE FROM project_managers WHERE workspace_id = %s AND user_id = %s", (ws, user))
    conn.execute(DEMOTE, (ws, user))


def remove(conn, ws, user):
    """Only deletes the membership, so the foreign key must delete its assignments."""
    conn.execute(REMOVE, (ws, user))


LOSE_ROLE = pytest.mark.parametrize("lose_role", [demote, remove])


@pytest.fixture
def two_connections():
    """Saved data both connections can see: a workspace, a project and a manager."""
    setup = psycopg.connect(DSN, autocommit=True)
    first, second = psycopg.connect(DSN), psycopg.connect(DSN)
    admin = make_user(setup)
    ws = make_workspace(setup, admin)
    project = make_project(setup, ws)
    manager = make_member(setup, ws, "manager")
    yield setup, first, second, ws, project, manager
    first.close()
    second.close()
    setup.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
    setup.execute("DELETE FROM users WHERE id IN (%s, %s)", (admin, manager))
    setup.close()


def role_of(conn, ws, user):
    row = one(conn, "SELECT role FROM memberships WHERE workspace_id = %s AND user_id = %s", ws, user)
    return row and row[0]


@LOSE_ROLE
def test_assigning_waits_for_a_role_loss_then_fails(two_connections, lose_role):
    setup, first, second, ws, p, user = two_connections
    lose_role(first, ws, user)
    result = finish_once_blocked(setup, first, second, lambda conn: lock_and_assign(conn, ws, p, user))
    assert result == "project_managers_role"
    assert managers(setup, p) == set()
    assert role_of(setup, ws, user) == ("member" if lose_role is demote else None)


@LOSE_ROLE
def test_role_loss_waits_for_an_assignment_then_clears_it(two_connections, lose_role):
    setup, first, second, ws, p, user = two_connections
    lock_and_assign(first, ws, p, user)
    result = finish_once_blocked(setup, first, second, lambda conn: lose_role(conn, ws, user))
    assert result == "ok"
    assert managers(setup, p) == set()
    assert role_of(setup, ws, user) == ("member" if lose_role is demote else None)


def test_assigning_and_demoting_do_not_deadlock(two_connections):
    """Demoting holds the membership. Assigning holds the project and waits for the membership.
    Demoting then logs the cleared project. That row's foreign key needs a KEY SHARE lock on
    the project, which FOR NO KEY UPDATE allows and FOR UPDATE would block.
    """
    setup, first, second, ws, p, user = two_connections
    assign(setup, ws, p, user)
    demote(first, ws, user)

    def log_cleared_project(conn):
        conn.execute("""INSERT INTO activity_log (workspace_id, project_id, entity_type, entity_id, action, changes)
                        VALUES (%s, %s, 'project', %s, 'updated', '{}')""", (ws, p, p))

    result = finish_once_blocked(setup, first, second, lambda conn: lock_and_assign(conn, ws, p, user),
                                 before_commit=log_cleared_project)
    assert result == "project_managers_role"
    assert managers(setup, p) == set()
    assert role_of(setup, ws, user) == "member"


# ---------- audit ----------

def test_activity_log_is_append_only_but_survives_user_delete(world):
    db, _admin, ws, p = world
    actor = make_user(db, "Ali")
    db.execute("""INSERT INTO activity_log (workspace_id, project_id, actor_id, entity_type, entity_id, action, changes)
                  VALUES (%s, %s, %s, 'project', %s, 'created', '{}')""", (ws, p, actor, p))
    db.execute("SAVEPOINT s")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("UPDATE activity_log SET action = 'deleted' WHERE workspace_id = %s", (ws,))
    db.execute("ROLLBACK TO SAVEPOINT s")
    db.execute("DELETE FROM users WHERE id = %s", (actor,))
    assert one(db, "SELECT actor_id FROM activity_log WHERE workspace_id = %s", ws)[0] is None


def test_notification_dedupe(world):
    db, admin, ws, p = world
    sql = """INSERT INTO notifications (workspace_id, recipient_id, type, project_id, dedupe_key)
             VALUES (%s, %s, 'predecessor_late', %s, 'late:x:2026-11-20')"""
    db.execute(sql, (ws, admin, p))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(sql, (ws, admin, p))
