"""One way to change fields and write the activity log, so every feature records changes the same way."""
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import ActivityLog, Base, User


def log_activity(
    db: Session, workspace_id: uuid.UUID, actor: User, entity: str, entity_id: uuid.UUID,
    action: str, changes: dict[str, Any], *, project_id: uuid.UUID | None = None,
) -> None:
    """Add an append-only row in the caller's transaction (the router commits).

    Pass `project_id` for a project and anything in it. The project's history is found by it.
    """
    db.add(ActivityLog(workspace_id=workspace_id, project_id=project_id, actor_id=actor.id,
                       entity_type=entity, entity_id=entity_id, action=action, changes=changes))


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):  # before date: a datetime is also a date
        # The database returns times in its own time zone. Use UTC, so one moment
        # always looks the same in the log.
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return list(value)  # a copy, so later edits to the object can't change the log row
    return value


def apply_changes(obj: Base, values: dict[str, Any]) -> dict[str, Any]:
    """Set only the fields that differ. Returns `{field: {"old", "new"}}` for `log_activity()`,
    or `{}` if nothing changed.
    """
    changes: dict[str, Any] = {}
    for field, new in values.items():
        old = getattr(obj, field)
        if old != new:
            changes[field] = {"old": _json_safe(old), "new": _json_safe(new)}
            setattr(obj, field, new)
    return changes
