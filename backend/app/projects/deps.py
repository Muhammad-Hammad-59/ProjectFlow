"""Who may edit, archive or restore a project.

    ManagedProject  the project, locked until the request ends. Admins may change any
                    project, and project managers only the ones they manage. The caller's
                    membership is locked too, so their role can't change meanwhile.

`Editor` only refuses workspace viewers. Their role in the project decides the rest.
Never use ManagedProject for task writes: project members must be able to change tasks.
"""
import uuid
from typing import Annotated

from fastapi import Depends

from app.db.models import Project
from app.db.session import Db
from app.projects.access import MANAGE_PROJECT, lock_project
from app.workspaces.deps import Editor


def get_managed_project(project_id: uuid.UUID, membership: Editor, db: Db) -> Project:
    return lock_project(db, membership, project_id, allowed=MANAGE_PROJECT).project


ManagedProject = Annotated[Project, Depends(get_managed_project)]
