"""Who may edit, archive or restore a project.

    ManagedProject  the project, locked until the request ends. Admins may change any
                    project, managers only the ones assigned to them. The caller's
                    membership is locked too, so their role can't change meanwhile.

Never use it for task writes: members must be able to change tasks.
"""
import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.db.models import Membership, Project
from app.db.session import Db
from app.projects import service
from app.workspaces import service as workspaces_service
from app.workspaces.deps import AnyMember

MANAGE_ROLES = frozenset({"admin", "manager"})


def require_manage_role(membership: AnyMember) -> Membership:
    """Refuses members and viewers. Checked before the project is loaded or locked, and again after."""
    if membership.role not in MANAGE_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins and assigned managers can change projects")
    return membership


def get_managed_project(
    project_id: uuid.UUID, membership: Annotated[Membership, Depends(require_manage_role)], db: Db,
) -> Project:
    project = service.get_project(db, membership.workspace_id, project_id, lock=True)
    # Check again after locking, admins too: their role or assignment may have changed while we waited.
    caller = require_manage_role(
        workspaces_service.lock_caller(db, membership.workspace_id, membership.user_id))
    service.require_can_manage(db, caller, project)
    return project


ManagedProject = Annotated[Project, Depends(get_managed_project)]
