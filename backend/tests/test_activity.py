"""apply_changes in app/db/activity.py, checked directly (no database needed)."""
import json
from datetime import date, datetime, timedelta, timezone

from app.db.activity import apply_changes
from app.db.models import Project, Workspace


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
