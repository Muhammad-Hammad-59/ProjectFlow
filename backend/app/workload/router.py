"""Workload route: hours per person per day for one project. A read, so anyone who can see
the project may ask, viewers included. Changes (reassigning, moving) use the task routes."""
import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.db.session import Db
from app.workload import service
from app.workload.schemas import WorkloadOut, WorkloadQuery
from app.workspaces.deps import AnyMember

router = APIRouter(prefix="/api/workspaces/{workspace_id}/projects/{project_id}", tags=["workload"])


@router.get("/workload")
def get_workload(
    project_id: uuid.UUID, query: Annotated[WorkloadQuery, Query()], membership: AnyMember, db: Db,
) -> WorkloadOut:
    return service.workload(db, membership, project_id, query)
