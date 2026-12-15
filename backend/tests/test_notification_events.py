"""The changes that send notifications: assigning a task, mentioning someone, moving other
people's tasks, changing someone's workspace or project role, and accepting an invite.
Each goes to the right person once, never to whoever made the change, and a refused change
sends nothing.

Reading and marking them is in test_notifications.py.
"""
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models import Notification
from app.db.session import SessionLocal
from tests.api_fixtures import (
    add_person,
    change_member,
    comments_url,
    invite,
    make_comment,
    make_project,
    make_task,
    mention,
    set_person,
    set_task,
    tasks_url,
)


def received(p, type):
    """Everything of one type the person has received, oldest first."""
    with SessionLocal() as db:
        return list(db.scalars(select(Notification).where(
            Notification.recipient_id == uuid.UUID(p.id), Notification.type == type)
            .order_by(Notification.created_at, Notification.id)))


def edit(client, ws_id, project, task, by, **values):
    version = client.get(tasks_url(ws_id, project, task), headers=by.headers).json()["version"]
    return client.patch(tasks_url(ws_id, project, task), json={"version": version, **values}, headers=by.headers)


def test_assigning_a_task(client, team):
    ws_id, p = team
    admin, manager, member, viewer = p["admin"], p["manager"], p["member"], p["viewer"]
    project = make_project(client, ws_id, admin)["id"]
    add_person(ws_id, project, manager, "manager")
    add_person(ws_id, project, member, "member")
    add_person(ws_id, project, viewer, "viewer")

    task = make_task(client, ws_id, project, admin, title="Build", owner_id=member.id)["id"]
    [note] = received(member, "task_assigned")
    assert (str(note.actor_id), str(note.project_id), str(note.task_id)) == (admin.id, project, task)
    assert received(member, "task_moved") == []  # a new task's first dates aren't a move

    assert edit(client, ws_id, project, task, admin, owner_id=manager.id).status_code == 200  # reassign
    assert len(received(manager, "task_assigned")) == 1
    assert edit(client, ws_id, project, task, manager, owner_id=None).status_code == 200  # unassign
    assert edit(client, ws_id, project, task, member, owner_id=member.id).status_code == 200  # themselves
    assert edit(client, ws_id, project, task, member, title="Build it").status_code == 200  # not the owner
    assert len(received(member, "task_assigned")) == 1
    assert len(received(manager, "task_assigned")) == 1

    # Refused changes send nothing: an old version, and a viewer.
    r = client.patch(tasks_url(ws_id, project, task), json={"version": 1, "owner_id": manager.id},
                     headers=admin.headers)
    assert r.status_code == 409
    r = client.post(tasks_url(ws_id, project), json={"title": "X", "owner_id": manager.id}, headers=viewer.headers)
    assert r.status_code == 403
    assert len(received(manager, "task_assigned")) == 1


def test_mentions_tell_only_new_people_once(client, team):
    ws_id, p = team
    admin, manager, member, viewer = p["admin"], p["manager"], p["member"], p["viewer"]
    project = make_project(client, ws_id, admin)["id"]
    add_person(ws_id, project, manager, "manager")
    add_person(ws_id, project, member, "member")
    add_person(ws_id, project, viewer, "viewer")
    task = make_task(client, ws_id, project, admin)["id"]

    comment = make_comment(client, ws_id, project, task, member, f"{mention(manager)} and {mention(member)}")["id"]
    [note] = received(manager, "mentioned")
    assert (str(note.comment_id), str(note.task_id), str(note.actor_id)) == (comment, task, member.id)
    assert received(member, "mentioned") == []  # mentioning yourself

    def rewrite(body):
        r = client.patch(comments_url(ws_id, project, task, comment), json={"body": body}, headers=member.headers)
        assert r.status_code == 200, r.text

    rewrite(f"{mention(manager)} and {mention(viewer)}")  # the viewer is new
    rewrite("Nobody now")
    rewrite(f"{mention(manager)} again")  # removed and added back: not told twice
    assert len(received(manager, "mentioned")) == 1
    assert len(received(viewer, "mentioned")) == 1

    # A mention the server refuses (someone outside the project) sends nothing to anyone.
    other = make_project(client, ws_id, admin, key="OPS", name="Ops")["id"]
    add_person(ws_id, other, member, "member")
    other_task = make_task(client, ws_id, other, admin)["id"]
    r = client.post(comments_url(ws_id, other, other_task), json={"body": f"{mention(manager)} {mention(viewer)}"},
                    headers=member.headers)
    assert r.status_code == 409
    assert len(received(viewer, "mentioned")) == 1


def test_moved_tasks_one_notification_per_owner(client, team, worked_example):
    ws_id, p = team
    manager, member = p["manager"], p["member"]
    project, ids = worked_example
    for title in ("Build", "Test"):
        set_task(ids[title], owner_id=member.id)
    set_task(ids["Docs"], owner_id=manager.id)

    # The manager makes Design a day longer: Build, Docs and Test all move.
    assert edit(client, ws_id, project, ids["Design"], manager, estimate=4).status_code == 200
    [note] = received(member, "task_moved")
    assert str(note.task_id) == ids["Build"]  # their first task by number
    assert str(note.actor_id) == manager.id
    assert note.data == {"count": 2, "old_start": "2026-11-05", "new_start": "2026-11-06",
                         "old_end": "2026-11-11", "new_end": "2026-11-12"}
    assert received(manager, "task_moved") == []  # their own change moved Docs

    # Done tasks aren't told; the member's own change tells nobody.
    set_task(ids["Test"], status="done", completed_at=datetime.now(UTC))
    assert edit(client, ws_id, project, ids["Design"], p["admin"], estimate=5).status_code == 200
    assert received(member, "task_moved")[-1].data["count"] == 1
    assert len(received(manager, "task_moved")) == 1
    assert edit(client, ws_id, project, ids["Build"], member, estimate=6).status_code == 200
    assert len(received(member, "task_moved")) == 2


def test_role_changes(client, team):
    ws_id, p = team
    admin, member = p["admin"], p["member"]
    project = make_project(client, ws_id, admin)["id"]

    assert set_person(client, ws_id, project, admin, member.id, "member").status_code == 200
    [added] = received(member, "role_changed")
    assert str(added.project_id) == project and added.data == {"old": None, "new": "member"}

    assert change_member(client, ws_id, admin, member, "viewer").status_code == 200
    notes = received(member, "role_changed")
    assert len(notes) == 2  # one for the workspace, none for the project roles it changed
    assert notes[-1].project_id is None and notes[-1].data == {"old": "member", "new": "viewer"}

    r = change_member(client, ws_id, member, admin, "member")  # refused: not an admin
    assert r.status_code == 403
    assert received(admin, "role_changed") == []


def test_accepted_invite_tells_whoever_sent_it(client, team, person):
    ws_id, p = team
    admin, manager = p["admin"], p["manager"]
    notes = received(admin, "invite_accepted")  # the team fixture's three
    assert sorted(n.data["role"] for n in notes) == ["manager", "member", "viewer"]
    assert str(notes[0].actor_id) == p["manager"].id

    newcomer = person("New Person")
    token = invite(client, ws_id, manager, newcomer.email, "member").json()["token"]
    assert client.post(f"/api/invitations/{token}/accept", headers=newcomer.headers).status_code == 200
    [note] = received(manager, "invite_accepted")
    assert str(note.actor_id) == newcomer.id and note.data == {"role": "member"}

    # Someone who has left the workspace isn't told.
    late = person("Late Person")
    token = invite(client, ws_id, manager, late.email, "viewer").json()["token"]
    assert change_member(client, ws_id, admin, manager, None).status_code == 204
    assert client.post(f"/api/invitations/{token}/accept", headers=late.headers).status_code == 200
    assert len(received(manager, "invite_accepted")) == 1
