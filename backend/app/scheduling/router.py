"""Preview routes: what a change would do to the plan, without saving it.

They change nothing, but only people who could save the change may ask: task editors for a
task, admins and the project's managers for the start date. `Editor` refuses workspace viewers
first; the services check the project role. Saving uses the normal edit routes.
"""
import uuid

from fastapi import APIRouter

from app.db.session import Db
from app.projects.service import preview_start
from app.scheduling.schemas import PreviewOut, StartPreviewIn
from app.tasks.preview import preview_task
from app.tasks.schemas import TaskPreviewIn
from app.workspaces.deps import Editor

router = APIRouter(prefix="/api/workspaces/{workspace_id}/projects/{project_id}", tags=["scheduling"])


@router.post("/tasks/{task_id}/preview")
def preview_task_change(
    project_id: uuid.UUID, task_id: uuid.UUID, data: TaskPreviewIn, membership: Editor, db: Db,
) -> PreviewOut:
    return preview_task(db, membership, project_id, task_id, data)


@router.post("/preview")
def preview_start_change(project_id: uuid.UUID, data: StartPreviewIn, membership: Editor, db: Db) -> PreviewOut:
    return preview_start(db, membership, project_id, data)
