"""Dashboard routes. Reads, so anyone who can see the project may ask, viewers included; the
workspace dashboard covers only the projects the caller can see."""
import uuid

from fastapi import APIRouter

from app.dashboard import service
from app.dashboard.schemas import ProjectDashboardOut, WorkspaceDashboardOut
from app.db.session import Db
from app.workspaces.deps import AnyMember

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["dashboard"])


@router.get("/dashboard")
def get_workspace_dashboard(membership: AnyMember, db: Db) -> WorkspaceDashboardOut:
    return service.workspace_dashboard(db, membership)


@router.get("/projects/{project_id}/dashboard")
def get_project_dashboard(project_id: uuid.UUID, membership: AnyMember, db: Db) -> ProjectDashboardOut:
    return service.project_dashboard(db, membership, project_id)
