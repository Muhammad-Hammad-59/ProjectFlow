"""Activity routes: who changed what, and when. Reads. Project and task feeds are for anyone who
can see the project, viewers included; the workspace's own history is for admins."""
import uuid

from fastapi import APIRouter

from app.activity import service
from app.activity.schemas import PAGE_SIZE, Before, FeedOut, Limit
from app.db.session import Db
from app.workspaces.deps import AnyMember

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["activity"])


@router.get("/activity")
def get_workspace_history(membership: AnyMember, db: Db, before: Before = None, limit: Limit = PAGE_SIZE) -> FeedOut:
    return service.workspace_history(db, membership, before, limit)


@router.get("/projects/{project_id}/activity")
def get_project_feed(
    project_id: uuid.UUID, membership: AnyMember, db: Db, before: Before = None, limit: Limit = PAGE_SIZE,
) -> FeedOut:
    return service.project_feed(db, membership, project_id, before, limit)


@router.get("/projects/{project_id}/tasks/{task_id}/activity")
def get_task_history(
    project_id: uuid.UUID, task_id: uuid.UUID, membership: AnyMember, db: Db,
    before: Before = None, limit: Limit = PAGE_SIZE,
) -> FeedOut:
    return service.task_history(db, membership, project_id, task_id, before, limit)
