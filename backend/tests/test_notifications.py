"""Notifications API: the inbox and unread count, what's hidden (other people, other workspaces,
projects the caller can't see now, deleted tasks), marking as read, `notify()` itself (never to
the actor, no repeats), and who can call the routes.

Rows are made with `notify()` directly. Plan F2 tests the changes that send them.
"""
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.db.models import Notification, User
from app.db.session import SessionLocal
from app.notifications.send import notify
from tests.api_fixtures import (
    add_person,
    add_task,
    make_project,
    make_workspace,
    remove_person,
    set_task,
)


def url(ws_id, *parts):
    return "/".join([f"/api/workspaces/{ws_id}/notifications", *parts])


def send(ws_id, to, type="task_assigned", *, actor=None, project_id=None, task_id=None, key=None, data=None):
    with SessionLocal() as db:
        notify(db, workspace_id=uuid.UUID(ws_id), recipients=[uuid.UUID(p.id) for p in to], type=type,
               actor=db.get(User, uuid.UUID(actor.id)) if actor else None,
               project_id=uuid.UUID(project_id) if project_id else None,
               task_id=uuid.UUID(task_id) if task_id else None, data=data, dedupe_key=key)
        db.commit()


def inbox(client, ws_id, by):
    r = client.get(url(ws_id), headers=by.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    r = client.get(url(ws_id, "unread"), headers=by.headers)
    assert r.status_code == 200 and r.json()["unread"] == body["unread"]  # both count the same ones
    return body


def saved(recipient, workspace_id=None):
    """How many rows a person has, hidden ones included."""
    with SessionLocal() as db:
        query = select(func.count()).select_from(Notification).where(Notification.recipient_id == uuid.UUID(recipient.id))
        if workspace_id:
            query = query.where(Notification.workspace_id == uuid.UUID(workspace_id))
        return db.scalar(query)


def test_inbox_shows_your_notifications_with_names(client, team):
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    project = make_project(client, ws_id, admin)["id"]
    add_person(ws_id, project, member, "member")
    task = add_task(ws_id, project, member)
    send(ws_id, [member], "role_changed", actor=admin, data={"old": "viewer", "new": "member"})
    send(ws_id, [member], actor=admin, project_id=project, task_id=task)
    send(ws_id, [p["manager"]], actor=admin, project_id=project, task_id=task)  # someone else's
    other_ws = make_workspace(client, admin)
    send(other_ws, [admin], "role_changed")  # another workspace

    body = inbox(client, ws_id, member)
    assert body["unread"] == 2
    newest, oldest = body["items"]
    assert newest["type"] == "task_assigned" and newest["read_at"] is None
    assert newest["actor"] == {"id": admin.id, "full_name": "Sara Admin"}
    assert newest["project"] == {"id": project, "key": "WEB", "name": "Website"}
    assert newest["task"]["id"] == task and newest["task"]["title"].startswith("Task ")
    assert oldest["type"] == "role_changed" and oldest["project"] is None and oldest["task"] is None
    assert oldest["data"] == {"old": "viewer", "new": "member"}
    # Only the team fixture's accepted invites: not the manager's, nor another workspace's.
    assert [n["type"] for n in inbox(client, ws_id, admin)["items"]] == ["invite_accepted"] * 3


def test_notify_never_tells_the_actor_and_never_repeats(client, team):
    ws_id, p = team
    member, manager = p["member"], p["manager"]
    send(ws_id, [member, manager], "mentioned", actor=member, key="mention:x")
    send(ws_id, [member, manager], "mentioned", actor=member, key="mention:x")
    send(ws_id, [manager], "mentioned", actor=member, key="mention:y")  # another event
    assert saved(member) == 0
    assert saved(manager) == 2
    send(ws_id, [member], "predecessor_late")  # the system (no actor), no key
    assert saved(member) == 1


def test_hidden_without_access_to_the_project_or_task(client, team):
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    project = make_project(client, ws_id, admin)["id"]
    add_person(ws_id, project, member, "member")
    task = add_task(ws_id, project, None)
    send(ws_id, [member], actor=admin, project_id=project, task_id=task)
    note = inbox(client, ws_id, member)["items"][0]["id"]

    assert remove_person(client, ws_id, project, admin, member.id).status_code == 204
    assert inbox(client, ws_id, member) == {"unread": 0, "items": []}
    assert client.post(url(ws_id, note, "read"), headers=member.headers).status_code == 404
    assert client.post(url(ws_id, "read-all"), headers=member.headers).status_code == 204
    assert saved(member) == 1  # hidden, not deleted

    add_person(ws_id, project, member, "viewer")  # access is back: still there, still unread
    assert inbox(client, ws_id, member)["unread"] == 1

    set_task(task, deleted_at=datetime.now(UTC))
    assert inbox(client, ws_id, member) == {"unread": 0, "items": []}


def test_mark_read_only_your_own(client, team):
    ws_id, p = team
    member, manager, viewer = p["member"], p["manager"], p["viewer"]
    send(ws_id, [member, manager, viewer], "role_changed", actor=p["admin"])
    send(ws_id, [member], "role_changed", actor=p["admin"])
    items = inbox(client, ws_id, member)["items"]
    assert len(items) == 2
    first = items[0]["id"]

    assert client.post(url(ws_id, first, "read"), headers=manager.headers).status_code == 404
    assert client.post(url(ws_id, str(uuid.uuid4()), "read"), headers=member.headers).status_code == 404
    assert client.post(url(ws_id, first, "read"), headers=member.headers).status_code == 204
    assert client.post(url(ws_id, first, "read"), headers=member.headers).status_code == 204  # again: no change
    body = inbox(client, ws_id, member)
    assert body["unread"] == 1 and body["items"][0]["read_at"] is not None
    assert inbox(client, ws_id, manager)["unread"] == 1  # untouched

    assert client.post(url(ws_id, "read-all"), headers=member.headers).status_code == 204
    assert inbox(client, ws_id, member)["unread"] == 0
    assert inbox(client, ws_id, manager)["unread"] == 1

    # Viewers can't change anything in a project, but their own inbox is theirs.
    viewer_note = inbox(client, ws_id, viewer)["items"][0]["id"]
    assert client.post(url(ws_id, viewer_note, "read"), headers=viewer.headers).status_code == 204
    assert inbox(client, ws_id, viewer)["unread"] == 0


def test_access(client, team, person):
    ws_id, p = team
    send(ws_id, [p["member"]], "role_changed")
    note = inbox(client, ws_id, p["member"])["items"][0]["id"]
    for method, path in (("get", url(ws_id)), ("get", url(ws_id, "unread")),
                         ("post", url(ws_id, "read-all")), ("post", url(ws_id, note, "read"))):
        assert getattr(client, method)(path).status_code == 401
        assert getattr(client, method)(path, headers=person("Outsider").headers).status_code == 404
    assert inbox(client, ws_id, p["member"])["unread"] == 1  # nobody else could mark it
