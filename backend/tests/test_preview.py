"""Previews: what a change would do to the plan, without saving it, and the late gap.

The worked example from docs/how-it-works.md: Design 3 days, then Build 5 and Docs 2, then
Test 2. The project starts Monday 2 November 2026 and ends on its target, Friday 13 November.
"""
import pytest

from tests.api_fixtures import (
    Person,
    add_person,
    everything,
    get_project,
    join,
    make_task,
    preview_task,
    project_url,
    set_archived,
    tasks_url,
)


def preview_start(client, ws_id, project_id, by: Person, **body):
    return client.post(f"{project_url(ws_id, project_id)}/preview", json=body, headers=by.headers)


def test_preview_saves_nothing_and_the_save_matches_it(client, team, worked_example):
    """Build slips a day: Build and Test move, and the project ends a working day after its target."""
    ws_id, p = team
    project, ids = worked_example
    before = everything(project)
    r = preview_task(client, ws_id, project, ids["Build"], p["member"], estimate=6)
    assert r.status_code == 200, r.text
    preview = r.json()
    assert everything(project) == before
    assert preview == {
        "project_end": "2026-11-13", "new_project_end": "2026-11-16",
        "target_end_date": "2026-11-13", "new_target_end_date": "2026-11-13",
        "late_by_days": None, "new_late_by_days": 1, "critical_changed": False,
        "moved": [
            {"id": ids["Build"], "key": "WEB-2", "title": "Build", "old_start": "2026-11-05", "old_end": "2026-11-11",
             "new_start": "2026-11-05", "new_end": "2026-11-12", "was_critical": True, "is_critical": True},
            {"id": ids["Test"], "key": "WEB-4", "title": "Test", "old_start": "2026-11-12", "old_end": "2026-11-13",
             "new_start": "2026-11-13", "new_end": "2026-11-16", "was_critical": True, "is_critical": True},
        ],
    }

    r = client.patch(tasks_url(ws_id, project, ids["Build"]), json={"version": 1, "estimate": 6},
                     headers=p["member"].headers)
    assert r.status_code == 200
    for moved in preview["moved"]:
        saved = client.get(tasks_url(ws_id, project, moved["id"]), headers=p["viewer"].headers).json()
        assert (saved["scheduled_start"], saved["scheduled_end"]) == (moved["new_start"], moved["new_end"])
    saved = get_project(client, ws_id, project, p["viewer"])
    assert (saved["projected_end_date"], saved["late_by_days"]) == ("2026-11-16", 1)


def test_change_inside_the_slack_moves_nothing_else(client, team, worked_example):
    """Docs has 3 days of slack, so a day more moves only Docs. The UI then saves without asking."""
    ws_id, p = team
    project, ids = worked_example
    preview = preview_task(client, ws_id, project, ids["Docs"], p["admin"], estimate=3).json()
    assert [m["id"] for m in preview["moved"]] == [ids["Docs"]]
    assert (preview["new_project_end"], preview["critical_changed"]) == ("2026-11-13", False)


def test_milestone_preview_uses_the_saves_rules(client, team, worked_example):
    """Turning Build into a milestone takes its 5 days out; a parent's estimate can't change."""
    ws_id, p = team
    project, ids = worked_example
    preview = preview_task(client, ws_id, project, ids["Build"], p["admin"], kind="milestone", estimate=4).json()
    assert preview["new_project_end"] == "2026-11-10"  # Design, then Docs, then Test: Mon 9 and Tue 10
    assert preview["critical_changed"] is True  # Docs joins the critical path
    parent = make_task(client, ws_id, project, p["admin"], title="Parent")["id"]
    make_task(client, ws_id, project, p["admin"], parent_id=parent)
    r = preview_task(client, ws_id, project, parent, p["admin"], estimate=2)
    assert (r.status_code, r.json()["detail"]) == (409, "Set estimates on the subtasks instead.")


def test_start_preview_and_late_gap(client, team, worked_example):
    """Starting Mon 28 Dec runs past New Year's Day (a working day here) to Fri 8 Jan."""
    ws_id, p = team
    project, _ = worked_example
    before = everything(project)
    r = preview_start(client, ws_id, project, p["manager"], start_date="2026-12-28", target_end_date="2026-12-31")
    assert r.status_code == 200, r.text
    preview = r.json()
    assert everything(project) == before
    assert (preview["new_project_end"], preview["new_target_end_date"], preview["new_late_by_days"]) == (
        "2027-01-08", "2026-12-31", 6)  # Fri 1, Mon 4 to Fri 8
    assert len(preview["moved"]) == 4
    r = preview_start(client, ws_id, project, p["manager"], start_date="2026-11-20")
    assert (r.status_code, r.json()["detail"]) == (409, "The target end date can't be before the start date.")


@pytest.mark.parametrize(("who", "task_code", "start_code"), [
    ("member", 200, 403),  # project members can edit tasks, but not the project
    ("viewer", 403, 403),  # a workspace viewer, refused before the project is loaded
    ("project viewer", 403, 403),  # a workspace member who only views this project
    ("outsider", 404, 404),
    ("archived", 409, 409),
])
def test_who_can_preview(client, person, team, worked_example, who, task_code, start_code):
    """The same people as the matching save."""
    ws_id, p = team
    project, ids = worked_example
    by = person("Out Sider") if who in ("outsider", "project viewer") else p["manager" if who == "archived" else who]
    if who == "project viewer":
        join(client, ws_id, p["admin"], by, "member")
        add_person(ws_id, project, by, "viewer")
    if who == "archived":
        set_archived(project)
    assert preview_task(client, ws_id, project, ids["Build"], by, estimate=6).status_code == task_code
    assert preview_start(client, ws_id, project, by, start_date="2026-11-03").status_code == start_code
