"""Dashboards: which tasks count, overdue in the workspace's time zone, tasks per person, the
workspace summary (only projects the caller can see), and who can read them."""
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import update

from app.dashboard import service
from app.db.models import Workspace
from app.db.session import SessionLocal
from tests.api_fixtures import (
    add_person,
    add_task,
    make_project,
    make_task,
    make_workspace,
    set_archived,
    set_task,
)

# 20:00 UTC on Tue 15 Dec 2026 is already Wed 16 Dec in Karachi (UTC+5).
EVENING = datetime(2026, 12, 15, 20, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: EVENING)


def project_dashboard(client, ws_id, project_id, by, status=200):
    r = client.get(f"/api/workspaces/{ws_id}/projects/{project_id}/dashboard", headers=by.headers)
    assert r.status_code == status, r.text
    return r.json()


def workspace_dashboard(client, ws_id, by, status=200):
    r = client.get(f"/api/workspaces/{ws_id}/dashboard", headers=by.headers)
    assert r.status_code == status, r.text
    return r.json()


def set_timezone(ws_id, zone):
    with SessionLocal() as db:
        db.execute(update(Workspace).where(Workspace.id == uuid.UUID(ws_id)).values(timezone=zone))
        db.commit()


def rows(body):
    """{name or None: (open, overdue, done)}"""
    return {r["full_name"]: (r["open"], r["overdue"], r["done"]) for r in body["people"]}


@pytest.fixture
def project(client, team):
    ws_id, p = team
    project_id = make_project(client, ws_id, p["admin"], start_date="2027-01-04", target_end_date="2027-01-29")["id"]
    add_person(ws_id, project_id, p["manager"], "manager")
    add_person(ws_id, project_id, p["member"], "member")
    add_person(ws_id, project_id, p["viewer"], "viewer")
    return project_id


def test_parents_and_deleted_tasks_dont_count(client, team, project):
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    empty = project_dashboard(client, ws_id, project, admin)
    assert empty["progress"] == {"done": 0, "total": 0} and empty["all_done"] is False
    assert rows(empty) == {"Manager Person": (0, 0, 0), "Member Person": (0, 0, 0)}  # no Unassigned row

    parent = make_task(client, ws_id, project, admin, title="Parent")["id"]
    make_task(client, ws_id, project, admin, title="Done sub", parent_id=parent, owner_id=member.id, status="done")
    make_task(client, ws_id, project, admin, title="Open sub", parent_id=parent)
    make_task(client, ws_id, project, admin, title="Launch", kind="milestone", owner_id=admin.id)
    add_task(ws_id, project, member, deleted=True)
    other = make_project(client, ws_id, admin, key="OTH")["id"]
    add_person(ws_id, other, member, "member")
    make_task(client, ws_id, other, admin, title="Elsewhere", owner_id=member.id)

    body = project_dashboard(client, ws_id, project, admin)
    # The two subtasks and the milestone: not the parent, not the deleted task, not the other project.
    assert body["progress"] == {"done": 1, "total": 3}
    assert body["by_status"] == {"todo": 2, "in_progress": 0, "in_review": 0, "done": 1}
    # An admin has no project role, but owns Launch, so gets a row.
    assert rows(body) == {"Manager Person": (0, 0, 0), "Member Person": (0, 0, 1), "Sara Admin": (1, 0, 0),
                          None: (1, 0, 0)}
    assert body["all_done"] is False


def test_overdue_uses_the_workspace_time_zone(client, team, project):
    ws_id, p = team
    admin = p["admin"]
    due = make_task(client, ws_id, project, admin, title="Due today", owner_id=p["member"].id)["id"]
    finished = make_task(client, ws_id, project, admin, title="Finished", status="done")["id"]
    set_task(due, scheduled_start="2026-12-15", scheduled_end="2026-12-15")
    set_task(finished, scheduled_start="2026-12-01", scheduled_end="2026-12-01")

    utc = project_dashboard(client, ws_id, project, admin)
    assert (utc["today"], utc["overdue_count"], utc["overdue"]) == ("2026-12-15", 0, [])

    set_timezone(ws_id, "Asia/Karachi")
    body = project_dashboard(client, ws_id, project, admin)
    assert (body["today"], body["overdue_count"]) == ("2026-12-16", 1)
    assert body["overdue"] == [{
        "id": due, "number": 1, "title": "Due today", "owner_id": p["member"].id, "owner_name": "Member Person",
        "scheduled_end": "2026-12-15", "days_late": 1,
    }]
    assert rows(body)["Member Person"] == (1, 1, 0)
    assert workspace_dashboard(client, ws_id, p["member"])["my_overdue_count"] == 1

    set_task(due, status="done", completed_at=EVENING)
    done = project_dashboard(client, ws_id, project, admin)
    assert (done["overdue_count"], done["all_done"]) == (0, True)


def test_workspace_dashboard_shows_only_what_the_caller_can_see(client, team, project):
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    make_task(client, ws_id, project, admin, title="Mine", owner_id=member.id)
    make_task(client, ws_id, project, admin, title="Not mine", owner_id=p["manager"].id)
    hidden = make_project(client, ws_id, admin, key="HID", name="Hidden")["id"]
    add_task(ws_id, hidden, member)  # left over from a role they no longer have
    archived = make_project(client, ws_id, admin, key="ARC", name="Archived")["id"]
    add_person(ws_id, archived, member, "member")
    set_archived(archived)

    assert [x["key"] for x in workspace_dashboard(client, ws_id, admin)["projects"]] == ["HID", "WEB"]
    body = workspace_dashboard(client, ws_id, member)
    assert [x["key"] for x in body["projects"]] == ["WEB"]
    assert body["projects"][0]["progress"] == {"done": 0, "total": 2}
    assert (body["my_open_count"], [t["title"] for t in body["my_tasks"]]) == (1, ["Mine"])
    assert body["my_tasks"][0]["key"] == "WEB-1"


def test_who_can_read(client, team, project, person):
    ws_id, p = team
    assert client.get(f"/api/workspaces/{ws_id}/dashboard").status_code == 401
    assert client.get(f"/api/workspaces/{ws_id}/projects/{project}/dashboard").status_code == 401
    project_dashboard(client, ws_id, project, p["viewer"])  # a project viewer can read it
    outsider = person("Out Sider")
    make_workspace(client, outsider)
    project_dashboard(client, ws_id, project, outsider, status=404)
    workspace_dashboard(client, ws_id, outsider, status=404)
    unassigned = make_project(client, ws_id, p["admin"], key="NOP")["id"]
    project_dashboard(client, ws_id, unassigned, p["member"], status=404)
    assert workspace_dashboard(client, ws_id, p["viewer"])["my_tasks"] == []
