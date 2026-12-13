"""Previewing a new estimate, unit, kind or start date: what would move, without saving anything.

The same role check and rules as the edit, but no locks: the save checks and calculates again.
"""
import uuid

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.db.models import Membership
from app.projects.access import EDIT_TASKS, check_role, get_project
from app.projects.service import require_active
from app.scheduling.schemas import PreviewOut
from app.scheduling.service import TaskChange, preview
from app.tasks.reading import live_tasks
from app.tasks.schemas import TaskPreviewIn
from app.tasks.service import check_schedule_change, edit_values


def preview_task(
    db: Session, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, data: TaskPreviewIn,
) -> PreviewOut:
    project = get_project(db, caller, project_id)
    check_role(db, caller, project, EDIT_TASKS)
    require_active(project)
    tasks = list(db.scalars(live_tasks(project)))
    task = next((t for t in tasks if t.id == task_id), None)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found")
    top_id = task.parent_id or task.id
    family = {t.id: t for t in tasks if top_id in (t.id, t.parent_id)}
    values = edit_values(data)  # a null start date previews clearing it
    check_schedule_change(db, project, task, family, values)  # may set a milestone's estimate to 0 in `values`
    return preview(db, project, change=TaskChange(task.id, **values))
