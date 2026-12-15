"""Activity feeds: one change is one group, names are read now, pages, a task's history (links
from both ends, deleted tasks), no comment text, nothing from another project, and who can read."""
import json

import pytest

from tests.api_fixtures import (
    add_person,
    make_comment,
    make_project,
    make_task,
    make_workspace,
    mention,
    saved_task,
    set_task,
    tasks_url,
)


def feed_url(ws_id, project_id=None, task_id=None):
    if project_id is None:
        return f"/api/workspaces/{ws_id}/activity"
    if task_id is None:
        return f"/api/workspaces/{ws_id}/projects/{project_id}/activity"
    return f"{tasks_url(ws_id, project_id, task_id)}/activity"


def read(client, url, by, status=200, **params):
    r = client.get(url, params=params, headers=by.headers)
    assert r.status_code == status, r.text
    return r.json()


@pytest.fixture
def example(client, team, worked_example):
    ws_id, p = team
    project, ids = worked_example
    return ws_id, p, project, ids


def test_one_change_is_one_group_with_current_names(client, example):
    ws_id, p, project, ids = example
    admin = p["admin"]
    other = make_project(client, ws_id, admin, key="OTH")["id"]
    elsewhere = make_task(client, ws_id, other, admin, title="Elsewhere")["id"]
    r = client.patch(tasks_url(ws_id, project, ids["Build"]), json={"version": saved_task(ids["Build"])[1], "estimate": 6},
                     headers=p["member"].headers)
    assert r.status_code == 200, r.text
    set_task(ids["Build"], title="Build it")  # renamed later: the feed shows the new title

    body = read(client, feed_url(ws_id, project), p["viewer"], limit=100)
    change = [i for i in body["items"] if i["request_id"] == body["items"][0]["request_id"]]
    # The estimate first, then a rescheduled row per moved task (in task id order), newest first here.
    assert (change[-1]["action"], change[-1]["task_id"]) == ("updated", ids["Build"])
    assert sorted((i["action"], i["task_id"]) for i in change[:-1]) == sorted(
        [("rescheduled", ids["Test"]), ("rescheduled", ids["Build"])])
    assert change[-1]["changes"] == {"estimate": {"old": 5, "new": 6}}
    assert body["people"][change[-1]["actor_id"]] == "Member Person"
    assert body["tasks"][ids["Build"]] == {"number": 2, "title": "Build it", "deleted": False}
    assert all(i["task_id"] != elsewhere for i in body["items"])
    assert elsewhere not in body["tasks"] and body["next_before"] is None


def test_pages_have_no_gaps_or_repeats(client, example):
    ws_id, p, project, _ = example
    everything = [i["id"] for i in read(client, feed_url(ws_id, project), p["admin"], limit=100)["items"]]
    seen, before = [], None
    while True:
        page = read(client, feed_url(ws_id, project), p["admin"], limit=3, **({"before": before} if before else {}))
        seen += [i["id"] for i in page["items"]]
        before = page["next_before"]
        if before is None:
            break
    assert seen == everything and len(everything) > 3


def test_task_history_links_and_deleted_tasks(client, example):
    ws_id, p, project, ids = example
    admin = p["admin"]
    design = read(client, feed_url(ws_id, project, ids["Design"]), p["viewer"])
    links = [i["changes"]["successor"] for i in design["items"] if i["entity_type"] == "dependency"]
    assert sorted(links) == sorted([ids["Build"], ids["Docs"]])  # filed under the tasks that wait

    assert client.delete(tasks_url(ws_id, project, ids["Docs"]), headers=admin.headers).status_code == 204
    docs = read(client, feed_url(ws_id, project, ids["Docs"]), admin)
    assert docs["items"][0]["action"] == "deleted"
    assert docs["tasks"][ids["Docs"]]["deleted"] is True

    other = make_project(client, ws_id, admin, key="OTH")["id"]
    elsewhere = make_task(client, ws_id, other, admin, title="Elsewhere")["id"]
    read(client, feed_url(ws_id, project, elsewhere), admin, status=404)


def test_comment_text_never_shows(client, example):
    ws_id, p, project, ids = example
    make_comment(client, ws_id, project, ids["Build"], p["member"], body=f"Secret plan for {mention(p['manager'])}")
    body = read(client, feed_url(ws_id, project, ids["Build"]), p["admin"])
    created = body["items"][0]
    assert (created["entity_type"], created["changes"]) == ("comment", {"mentions": {"old": [], "new": [p["manager"].id]}})
    assert body["people"][p["manager"].id] == "Manager Person"
    assert "Secret plan" not in json.dumps(body)


def test_who_can_read(client, example, person):
    ws_id, p, project, ids = example
    admin = p["admin"]
    history = read(client, feed_url(ws_id), admin, limit=100)
    assert {i["entity_type"] for i in history["items"]} >= {"workspace", "invitation", "membership"}
    assert all(i["task_id"] is None for i in history["items"])
    assert history["people"][p["viewer"].id] == "Viewer Person"  # whoever joined
    for role in ("manager", "member", "viewer"):
        read(client, feed_url(ws_id), p[role], status=403)

    outsider = person("Out Sider")
    make_workspace(client, outsider)
    for url in (feed_url(ws_id), feed_url(ws_id, project), feed_url(ws_id, project, ids["Build"])):
        assert client.get(url).status_code == 401
        read(client, url, outsider, status=404)
    hidden = make_project(client, ws_id, admin, key="HID")["id"]
    read(client, feed_url(ws_id, hidden), p["member"], status=404)
    add_person(ws_id, hidden, p["member"], "viewer")
    read(client, feed_url(ws_id, hidden), p["member"])
