"""app/db/activity.py, checked directly. Only the last test uses the database."""
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.activity import apply_changes, log_activity
from app.db.models import ActivityLog, Project, Task, User, Workspace
from app.db.session import SessionLocal


def test_only_changed_fields_are_set_and_returned():
    project = Project(name="Old", description=None, start_date=date(2026, 12, 1))
    changes = apply_changes(project, {"name": "New", "description": None, "start_date": date(2026, 12, 2)})
    assert changes == {"name": {"old": "Old", "new": "New"},
                       "start_date": {"old": "2026-12-01", "new": "2026-12-02"}}
    assert (project.name, project.description, project.start_date) == ("New", None, date(2026, 12, 2))
    assert json.loads(json.dumps(changes)) == changes
    assert apply_changes(project, {"name": "New"}) == {}


def test_times_are_logged_in_utc():
    project = Project(archived_at=datetime(2026, 12, 1, 4, 30, tzinfo=timezone(timedelta(hours=5))))
    assert apply_changes(project, {"archived_at": None}) == {
        "archived_at": {"old": "2026-11-30T23:30:00+00:00", "new": None},
    }


def test_lists_are_copied():
    old, new = [1, 2], [1, 2, 3]
    changes = apply_changes(Workspace(working_days=old), {"working_days": new})
    old.append(9)
    new.append(9)
    assert changes == {"working_days": {"old": [1, 2], "new": [1, 2, 3]}}


@pytest.mark.parametrize(("old", "new", "logged"), [
    (Decimal("0.00"), Decimal("3.00"), [0, 3]), (Decimal(9999), Decimal("1.25"), [9999, 1.25]),
    (Decimal("0.1"), None, [0.1, None]),
])
def test_decimals_are_logged_as_numbers(old, new, logged):
    changes = apply_changes(Task(estimate=old), {"estimate": new})
    values = [changes["estimate"]["old"], changes["estimate"]["new"]]
    assert values == logged and [type(v) for v in values] == [type(v) for v in logged]  # 3, not 3.0
    assert json.loads(json.dumps(changes)) == changes


def test_ids_are_logged_as_text():
    owner = uuid.uuid4()
    task = Task(owner_id=owner)
    changes = apply_changes(task, {"owner_id": None})
    assert changes == {"owner_id": {"old": str(owner), "new": None}}
    assert json.loads(json.dumps(changes)) == changes and task.owner_id is None


def test_values_inside_lists_can_be_saved_as_json():
    item = uuid.uuid4()
    changes = apply_changes(Workspace(working_days=[]), {"working_days": [item, Decimal("1.50"), date(2026, 12, 1)]})
    assert changes["working_days"]["new"] == [str(item), 1.5, "2026-12-01"]
    json.dumps(changes)


def test_task_and_request_ids_are_saved_and_optional(team):
    ws_id, p = team
    entity, task_id, request_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with SessionLocal() as db:
        actor = db.get(User, uuid.UUID(p["admin"].id))
        log_activity(db, uuid.UUID(ws_id), actor, "task", entity, "updated", {})
        log_activity(db, uuid.UUID(ws_id), actor, "task", entity, "updated", {},
                     task_id=task_id, request_id=request_id)
        db.commit()
        rows = db.execute(select(ActivityLog.task_id, ActivityLog.request_id)
                          .where(ActivityLog.entity_id == entity).order_by(ActivityLog.id)).all()
    assert [tuple(row) for row in rows] == [(None, None), (task_id, request_id)]
