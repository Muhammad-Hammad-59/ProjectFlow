"""The daily late check: who is told, only once per end date, never about Done, deleted,
unassigned or archived work, and "today" in the workspace's time zone.

The worked example: Design ends Wed 4 Nov 2026; Build and Docs wait for it; Test waits for both.
"""
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select, update

from app.db.models import Notification, Workspace
from app.db.session import SessionLocal
from app.notifications.late import check_late
from tests.api_fixtures import set_project, set_task

THURSDAY_MORNING = datetime(2026, 11, 5, 9, 0, tzinfo=UTC)  # Design is a day late


def run(now=THURSDAY_MORNING):
    with SessionLocal() as db:
        late = check_late(db, now)
        db.commit()
    return late


def late_notes(p):
    with SessionLocal() as db:
        return list(db.scalars(select(Notification).where(
            Notification.recipient_id == uuid.UUID(p.id), Notification.type == "predecessor_late")
            .order_by(Notification.created_at, Notification.id)))


def set_timezone(ws_id, zone):
    with SessionLocal() as db:
        db.execute(update(Workspace).where(Workspace.id == uuid.UUID(ws_id)).values(timezone=zone))
        db.commit()


def test_waiting_owners_are_told_once(client, team, worked_example):
    ws_id, p = team
    project, ids = worked_example
    set_task(ids["Build"], owner_id=p["member"].id)
    set_task(ids["Docs"], owner_id=p["manager"].id)
    set_task(ids["Test"], owner_id=p["admin"].id)

    # 23:00 UTC on Wed 4 Nov: Design ends today, so it isn't late yet...
    evening = datetime(2026, 11, 4, 23, 0, tzinfo=UTC)
    run(evening)
    assert late_notes(p["member"]) == []
    # ...but in Karachi (UTC+5) it's already Thursday.
    set_timezone(ws_id, "Asia/Karachi")
    run(evening)
    [note] = late_notes(p["member"])
    assert (str(note.task_id), str(note.project_id), note.actor_id) == (ids["Build"], project, None)
    assert note.data == {"predecessor_id": ids["Design"], "due": "2026-11-04"}
    assert len(late_notes(p["manager"])) == 1
    assert late_notes(p["admin"]) == []  # Test waits for Build and Docs, which aren't late

    run()
    run()  # again, as the hourly check would: nothing new
    assert len(late_notes(p["member"])) == 1

    # The bell names the late task.
    r = client.get(f"/api/workspaces/{ws_id}/notifications", headers=p["member"].headers)
    [item] = r.json()["items"]
    assert item["waits_for"]["id"] == ids["Design"] and item["waits_for"]["title"] == "Design"
    assert item["task"]["title"] == "Build"

    # Its end moves to another day and it's still late: a new date, so a new notification.
    set_task(ids["Design"], scheduled_end=date(2026, 11, 3))
    run()
    assert [n.data["due"] for n in late_notes(p["member"])] == ["2026-11-04", "2026-11-03"]


def test_nothing_for_done_deleted_unassigned_or_archived_work(client, team, worked_example):
    _, p = team
    project, ids = worked_example
    member = p["member"]
    set_task(ids["Build"], owner_id=member.id)  # Docs stays unassigned

    set_task(ids["Design"], status="done", completed_at=datetime.now(UTC))  # the late one is Done
    run()
    set_task(ids["Design"], status="todo", completed_at=None)
    set_task(ids["Build"], status="done", completed_at=datetime.now(UTC))  # the waiting one is Done
    run()
    set_task(ids["Build"], status="todo", completed_at=None, deleted_at=datetime.now(UTC))  # deleted
    run()
    set_task(ids["Build"], deleted_at=None)
    set_project(project, archived_at=datetime.now(UTC))  # archived project
    run()
    assert late_notes(member) == []
    assert late_notes(p["manager"]) == [] and late_notes(p["admin"]) == []

    set_project(project, archived_at=None)  # restored: now it's sent
    assert run() >= 1
    assert len(late_notes(member)) == 1
