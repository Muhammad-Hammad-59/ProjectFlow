"""Workload API: hours per person per day, the over-the-limit flag, which tasks count, other
projects (only those the caller can see), the range, and who can read it.

The worked example runs Mon 2 to Fri 13 Nov 2026: Design 2-4, Build 5-11, Docs 5-6, Test 12-13.
"""
from datetime import UTC, datetime

import pytest

from tests.api_fixtures import (
    add_person,
    join,
    make_project,
    make_task,
    make_workspace,
    set_archived,
    set_task,
    tasks_url,
)

RANGE = {"start": "2026-11-02", "end": "2026-11-15"}


def url(ws_id, project_id):
    return f"/api/workspaces/{ws_id}/projects/{project_id}/workload"


def get(client, ws_id, project_id, by, **params):
    r = client.get(url(ws_id, project_id), params=params or RANGE, headers=by.headers)
    assert r.status_code == 200, r.text
    return r.json()


def cells(body, user_id):
    """{day: (hours, over)} for one person, or for the Unassigned row with None."""
    row = body["unassigned"] if user_id is None else next(r for r in body["people"] if r["user_id"] == user_id)
    return {c["day"]: (c["hours"], c["over"]) for c in row["cells"]}


def own(ids, owner, *titles):
    for title in titles:
        set_task(ids[title], owner_id=owner.id)


@pytest.fixture
def example(client, team, worked_example):
    ws_id, p = team
    project, ids = worked_example
    return ws_id, p, project, ids


def test_hours_are_spread_and_over_the_limit_is_flagged(client, example):
    ws_id, p, project, ids = example
    own(ids, p["member"], "Design", "Build", "Docs")
    body = get(client, ws_id, project, p["admin"])
    assert body["limit"] == 8
    assert cells(body, p["member"].id) == {
        # Design: 3 days x 8 h, exactly the limit, so not over.
        "2026-11-02": (8, False), "2026-11-03": (8, False), "2026-11-04": (8, False),
        # Build and Docs overlap: 16 h. The weekend gets nothing.
        "2026-11-05": (16, True), "2026-11-06": (16, True),
        "2026-11-09": (8, False), "2026-11-10": (8, False), "2026-11-11": (8, False),
    }
    member_row = next(r for r in body["people"] if r["user_id"] == p["member"].id)
    assert member_row["total"] == 80
    assert cells(body, None) == {"2026-11-12": (8, False), "2026-11-13": (8, False)}  # Test, no owner
    saturday = next(d for d in body["days"] if d["day"] == "2026-11-07")
    assert saturday == {"day": "2026-11-07", "working": False, "holiday": None}
    docs = next(t for t in body["tasks"] if t["id"] == ids["Docs"])
    assert docs["hours"] == [{"day": "2026-11-05", "hours": 8}, {"day": "2026-11-06", "hours": 8}]
    assert docs["key"].endswith("-3") and docs["this_project"] is True


def test_uneven_hours_and_holidays(client, team):
    ws_id, p = team
    admin = p["admin"]
    r = client.post(f"/api/workspaces/{ws_id}/holidays", json={"date": "2026-11-03", "name": "Founders day"},
                    headers=admin.headers)
    assert r.status_code == 201, r.text
    project = make_project(client, ws_id, admin, start_date="2026-11-02", target_end_date="2026-11-30")["id"]
    # 20 hours takes 3 working days (Mon, Wed, Thu: Tuesday is a holiday), 6.67 each.
    make_task(client, ws_id, project, admin, owner_id=admin.id, estimate=20, estimate_unit="hours")
    body = get(client, ws_id, project, admin)
    assert cells(body, admin.id) == {
        "2026-11-02": (6.67, False), "2026-11-04": (6.67, False), "2026-11-05": (6.67, False)}
    assert next(r for r in body["people"] if r["user_id"] == admin.id)["total"] == 20
    tuesday = next(d for d in body["days"] if d["day"] == "2026-11-03")
    assert tuesday == {"day": "2026-11-03", "working": False, "holiday": "Founders day"}


def test_only_open_leaf_tasks_count(client, team):
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    project = make_project(client, ws_id, admin, start_date="2026-11-02", target_end_date="2026-11-30")["id"]
    add_person(ws_id, project, member, "member")
    parent = make_task(client, ws_id, project, admin, title="Parent", owner_id=member.id)["id"]
    sub = make_task(client, ws_id, project, admin, title="Sub", owner_id=member.id, parent_id=parent, estimate=1)
    done = make_task(client, ws_id, project, admin, title="Done", owner_id=member.id, estimate=1)["id"]
    gone = make_task(client, ws_id, project, admin, title="Gone", owner_id=member.id, estimate=1)["id"]
    make_task(client, ws_id, project, admin, title="Launch", owner_id=member.id, kind="milestone")
    set_task(done, status="done", completed_at=datetime.now(UTC))
    set_task(gone, deleted_at=datetime.now(UTC))
    body = get(client, ws_id, project, admin)
    assert [t["id"] for t in body["tasks"]] == [sub["id"]]
    assert cells(body, member.id) == {"2026-11-02": (8, False)}


def test_who_has_a_row(client, example):
    ws_id, p, project, ids = example
    own(ids, p["admin"], "Test")  # admins have no project role, but own tasks
    body = get(client, ws_id, project, p["member"])
    names = {r["user_id"] for r in body["people"]}
    assert names == {p["admin"].id, p["manager"].id, p["member"].id}  # no viewer
    assert body["unassigned"]["user_id"] is None


def test_other_projects_count_only_when_the_caller_can_see_them(client, example):
    ws_id, p, project, ids = example
    admin, manager, member = p["admin"], p["manager"], p["member"]
    own(ids, member, "Design")

    def side_project(key, *people):
        other = make_project(client, ws_id, admin, key=key, start_date="2026-11-02",
                             target_end_date="2026-11-30")["id"]
        for person in people:
            add_person(ws_id, other, person, "member")
        task = make_task(client, ws_id, other, admin, title=key, owner_id=member.id, estimate=1)["id"]
        return other, task

    _, shared = side_project("SHR", member, manager)  # the manager can see it
    _, hidden = side_project("HID", member)  # the manager can't
    archived, old = side_project("ARC", member, manager)
    set_archived(archived)

    as_manager = get(client, ws_id, project, manager)
    assert {t["id"] for t in as_manager["tasks"]} >= {shared}
    assert hidden not in {t["id"] for t in as_manager["tasks"]}
    assert old not in {t["id"] for t in as_manager["tasks"]}
    assert "HID" not in str(as_manager)
    assert cells(as_manager, member.id)["2026-11-02"] == (16, True)  # Design + SHR
    assert next(t for t in as_manager["tasks"] if t["id"] == shared)["this_project"] is False

    # Admins see every project, so the hidden one counts for them.
    assert cells(get(client, ws_id, project, admin), member.id)["2026-11-02"] == (24, True)


def test_range(client, example):
    ws_id, p, project, ids = example
    own(ids, p["member"], "Build")
    body = get(client, ws_id, project, p["admin"], start="2026-11-10", end="2026-11-10")
    assert [d["day"] for d in body["days"]] == ["2026-11-10"]
    assert cells(body, p["member"].id) == {"2026-11-10": (8, False)}
    build = next(t for t in body["tasks"] if t["id"] == ids["Build"])
    assert build["hours"] == [{"day": "2026-11-10", "hours": 8}]  # clipped to the range
    for params in ({"start": "2026-11-10", "end": "2026-11-09"},  # backwards
                   {"start": "2026-11-01", "end": "2027-02-01"},  # 93 days
                   {"start": "1999-12-31", "end": "2000-01-01"},
                   {"start": "2026-11-01"}):
        r = client.get(url(ws_id, project), params=params, headers=p["admin"].headers)
        assert r.status_code == 422, params
    r = client.get(url(ws_id, project), params={"start": "2026-11-01", "end": "2027-01-31"},
                   headers=p["admin"].headers)
    assert r.status_code == 200  # 92 days


def test_reassigning_moves_the_hours(client, example):
    ws_id, p, project, ids = example
    own(ids, p["member"], "Build", "Docs")
    version = client.get(tasks_url(ws_id, project, ids["Docs"]), headers=p["admin"].headers).json()["version"]
    r = client.patch(tasks_url(ws_id, project, ids["Docs"]), json={"version": version, "owner_id": p["manager"].id},
                     headers=p["member"].headers)
    assert r.status_code == 200, r.text
    body = get(client, ws_id, project, p["member"])
    assert cells(body, p["member"].id)["2026-11-05"] == (8, False)
    assert cells(body, p["manager"].id) == {"2026-11-05": (8, False), "2026-11-06": (8, False)}


def test_who_can_read_it(client, person, team, example):
    ws_id, p, project, _ = example
    assert client.get(url(ws_id, project), params=RANGE).status_code == 401
    outsider = person("Out Sider")
    make_workspace(client, outsider)
    assert client.get(url(ws_id, project), params=RANGE, headers=outsider.headers).status_code == 404
    unassigned = person("No Role")
    join(client, ws_id, p["admin"], unassigned, "member")
    assert client.get(url(ws_id, project), params=RANGE, headers=unassigned.headers).status_code == 404
    for role in ("viewer", "member", "manager", "admin"):
        get(client, ws_id, project, p[role])  # the viewer has a project role in the example
