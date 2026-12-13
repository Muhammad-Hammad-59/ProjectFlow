"""A task's "don't start before" date (`start_no_earlier_than`), set by dragging a timeline bar.

The worked example from docs/how-it-works.md (`worked_example`): Design 3 days, then Build 5 and
Docs 2, then Test 2, from Mon 2 Nov 2026 to its target, Fri 13 Nov. Docs has 3 days of slack.
"""
import pytest

from tests.api_fixtures import (
    add_person,
    everything,
    get_project,
    join,
    list_tasks,
    make_task,
    preview_task,
    schedule_logs,
    set_archived,
    task_logs,
    tasks_url,
)

HOLD = "start_no_earlier_than"


def hold(client, ws_id, project_id, task_id, by, day, version=1, **more):
    return client.patch(tasks_url(ws_id, project_id, task_id), json={"version": version, HOLD: day, **more},
                        headers=by.headers)


def tasks_by_title(client, ws_id, project_id, by):
    return {t["title"]: t for t in list_tasks(client, ws_id, project_id, by)}


def test_set_keep_and_clear(client, team, worked_example):
    """Holding Docs to Mon 9 Nov uses 2 of its 3 days of slack. Other edits keep the date; null clears it."""
    ws_id, p = team
    project, ids = worked_example
    r = hold(client, ws_id, project, ids["Docs"], p["member"], "2026-11-09")
    assert r.status_code == 200, r.text
    docs = r.json()
    assert (docs[HOLD], docs["scheduled_start"], docs["scheduled_end"]) == ("2026-11-09", "2026-11-09", "2026-11-10")
    assert (docs["slack_days"], docs["version"]) == (1, 2)
    assert tasks_by_title(client, ws_id, project, p["viewer"])["Test"]["scheduled_start"] == "2026-11-12"

    updated = [row for row in task_logs(project) if row.action == "updated"]
    assert [row.changes for row in updated] == [{HOLD: {"old": None, "new": "2026-11-09"}}]
    moved = [row for row in schedule_logs(project) if row.request_id == updated[0].request_id]
    assert [str(row.entity_id) for row in moved] == [ids["Docs"]]  # nothing else moved

    r = client.patch(tasks_url(ws_id, project, ids["Docs"]), json={"version": 2, "title": "Docs v2"},
                     headers=p["member"].headers)
    assert r.json()[HOLD] == "2026-11-09"  # not sent is not null

    r = hold(client, ws_id, project, ids["Docs"], p["member"], None, version=3)
    assert r.status_code == 200, r.text
    assert (r.json()[HOLD], r.json()["scheduled_start"]) == (None, "2026-11-05")


def test_past_the_slack_moves_the_end_and_the_critical_path(client, team, worked_example):
    """Docs held to Wed 11 Nov now decides the end: Test moves to Fri 13 to Mon 16, a day late."""
    ws_id, p = team
    project, ids = worked_example
    assert hold(client, ws_id, project, ids["Docs"], p["admin"], "2026-11-11").status_code == 200
    t = tasks_by_title(client, ws_id, project, p["viewer"])
    assert (t["Test"]["scheduled_start"], t["Test"]["scheduled_end"]) == ("2026-11-13", "2026-11-16")
    assert t["Docs"]["is_critical"] and t["Test"]["is_critical"]
    assert (t["Design"]["slack_days"], t["Build"]["slack_days"]) == (1, 1)
    saved = get_project(client, ws_id, project, p["viewer"])
    assert (saved["projected_end_date"], saved["late_by_days"]) == ("2026-11-16", 1)


@pytest.mark.parametrize(("title", "day", "message"), [
    ("Test", "2026-11-11", "WEB-4 Test can't start before Thu 12 Nov 2026, when WEB-2 Build ends."),
    ("Design", "2026-10-30", "WEB-1 Design can't start before Mon 2 Nov 2026, when the project starts."),
])
def test_too_early_is_refused_by_preview_and_save(client, team, worked_example, title, day, message):
    ws_id, p = team
    project, ids = worked_example
    before = everything(project)
    r = preview_task(client, ws_id, project, ids[title], p["member"], **{HOLD: day})
    assert (r.status_code, r.json()["detail"]) == (409, message)
    r = hold(client, ws_id, project, ids[title], p["member"], day)
    assert (r.status_code, r.json()["detail"]) == (409, message)
    assert everything(project) == before


def test_a_weekend_just_before_the_earliest_day_is_allowed(client, team, worked_example):
    """Sun 1 Nov means Mon 2 Nov, the project's first day, so nothing moves."""
    ws_id, p = team
    project, ids = worked_example
    r = hold(client, ws_id, project, ids["Design"], p["member"], "2026-11-01")
    assert r.status_code == 200, r.text
    assert (r.json()[HOLD], r.json()["scheduled_start"]) == ("2026-11-01", "2026-11-02")


def test_only_tasks_without_subtasks(client, team, worked_example):
    ws_id, p = team
    project, _ = worked_example
    admin = p["admin"]
    parent = make_task(client, ws_id, project, admin, title="Parent")["id"]
    make_task(client, ws_id, project, admin, parent_id=parent)
    r = hold(client, ws_id, project, parent, admin, "2026-11-03")
    assert (r.status_code, r.json()["detail"]) == (409, "Tasks with subtasks follow their subtasks.")

    held = make_task(client, ws_id, project, admin, title="Held")["id"]
    assert hold(client, ws_id, project, held, admin, "2026-11-03").status_code == 200
    r = client.post(tasks_url(ws_id, project), json={"title": "Sub", "parent_id": held}, headers=admin.headers)
    assert (r.status_code, r.json()["detail"]) == (409, "Clear this task's start date before adding subtasks.")


def test_preview_matches_the_save(client, team, worked_example):
    ws_id, p = team
    project, ids = worked_example
    before = everything(project)
    preview = preview_task(client, ws_id, project, ids["Docs"], p["member"], **{HOLD: "2026-11-11"}).json()
    assert everything(project) == before
    assert (preview["new_project_end"], preview["new_late_by_days"], preview["critical_changed"]) == (
        "2026-11-16", 1, True)
    assert {m["id"] for m in preview["moved"]} == {ids["Docs"], ids["Test"]}

    assert hold(client, ws_id, project, ids["Docs"], p["member"], "2026-11-11").status_code == 200
    saved = {t["id"]: t for t in list_tasks(client, ws_id, project, p["viewer"])}
    for m in preview["moved"]:
        assert (saved[m["id"]]["scheduled_start"], saved[m["id"]]["scheduled_end"]) == (m["new_start"], m["new_end"])

    cleared = preview_task(client, ws_id, project, ids["Docs"], p["member"], **{HOLD: None}).json()
    assert cleared["new_project_end"] == "2026-11-13"  # null previews clearing it


def test_a_slipping_predecessor_moves_a_held_task(client, team, worked_example):
    """The date is only a lower limit: when Design ends later than it, Docs follows Design, and
    the date is kept."""
    ws_id, p = team
    project, ids = worked_example
    assert hold(client, ws_id, project, ids["Docs"], p["member"], "2026-11-09").status_code == 200
    r = client.patch(tasks_url(ws_id, project, ids["Design"]), json={"version": 1, "estimate": 7},
                     headers=p["member"].headers)
    assert r.status_code == 200, r.text  # Design now ends Tue 10 Nov
    docs = tasks_by_title(client, ws_id, project, p["viewer"])["Docs"]
    assert (docs[HOLD], docs["scheduled_start"]) == ("2026-11-09", "2026-11-11")


def test_an_old_version_is_refused(client, team, worked_example):
    ws_id, p = team
    project, ids = worked_example
    assert hold(client, ws_id, project, ids["Docs"], p["member"], "2026-11-09").status_code == 200
    r = hold(client, ws_id, project, ids["Docs"], p["manager"], "2026-11-10")
    assert (r.status_code, r.json()["detail"]) == (409, "Someone else changed this task. Reload and try again.")


@pytest.mark.parametrize(("who", "code"), [
    ("member", 200),
    ("viewer", 403),  # a workspace viewer
    ("project viewer", 403),  # a workspace member who only views this project
    ("outsider", 404),
    ("archived", 409),
    ("nobody", 401),
])
def test_who_can_set_it(client, person, team, worked_example, who, code):
    """The same people as editing tasks; a preview answers the same."""
    ws_id, p = team
    project, ids = worked_example
    by = person("Out Sider") if who in ("outsider", "project viewer", "nobody") else p[
        "manager" if who == "archived" else who]
    if who == "project viewer":
        join(client, ws_id, p["admin"], by, "member")
        add_person(ws_id, project, by, "viewer")
    if who == "archived":
        set_archived(project)
    if who == "nobody":
        by.headers = {}
    r = hold(client, ws_id, project, ids["Docs"], by, "2026-11-09")
    assert r.status_code == code, r.text
    assert preview_task(client, ws_id, project, ids["Build"], by, **{HOLD: "2026-11-09"}).status_code == code
