"""Project routes. People only see the projects they have a role in, and admins see them all.
Only admins can create projects. Admins and the project's managers can edit, archive and
restore it (ManagedProject) and manage its people."""
import uuid

from fastapi import APIRouter, status

from app.auth.deps import CurrentUser
from app.db.session import Db
from app.projects import access, service
from app.projects.deps import ManagedProject
from app.projects.schemas import ProjectCreate, ProjectOut, ProjectPersonUpdate, ProjectUpdate
from app.workspaces.deps import Admin, AnyMember, Editor

router = APIRouter(prefix="/api/workspaces/{workspace_id}/projects", tags=["projects"])


@router.get("")
def list_projects(membership: AnyMember, db: Db, archived: bool = False) -> list[ProjectOut]:
    """Active projects, or only archived ones with `?archived=true`."""
    projects = service.list_projects(db, membership, archived=archived)
    return service.to_out_list(db, membership, projects)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_project(data: ProjectCreate, admin: Admin, user: CurrentUser, db: Db) -> ProjectOut:
    project = service.create_project(db, user, admin.workspace_id, data)
    out = service.to_out(db, admin, project)
    db.commit()
    return out


@router.get("/{project_id}")
def get_project(project_id: uuid.UUID, membership: AnyMember, db: Db) -> ProjectOut:
    """One project, active or archived."""
    return service.to_out(db, membership, access.get_project(db, membership, project_id))


@router.patch("/{project_id}")
def update_project(
    data: ProjectUpdate, project: ManagedProject, membership: AnyMember, user: CurrentUser, db: Db,
) -> ProjectOut:
    service.update_project(db, user, project, data)
    out = service.to_out(db, membership, project)
    db.commit()
    return out


@router.post("/{project_id}/archive")
def archive_project(project: ManagedProject, membership: AnyMember, user: CurrentUser, db: Db) -> ProjectOut:
    service.archive_project(db, user, project)
    out = service.to_out(db, membership, project)
    db.commit()
    return out


@router.post("/{project_id}/restore")
def restore_project(project: ManagedProject, membership: AnyMember, user: CurrentUser, db: Db) -> ProjectOut:
    service.restore_project(db, user, project)
    out = service.to_out(db, membership, project)
    db.commit()
    return out


@router.put("/{project_id}/people/{user_id}")
def set_person_role(
    project_id: uuid.UUID, user_id: uuid.UUID, data: ProjectPersonUpdate,
    membership: Editor, user: CurrentUser, db: Db,
) -> ProjectOut:
    """Add someone to the project, or change their role in it."""
    project = service.set_person_role(db, user, membership, project_id, user_id, data.role)
    out = service.to_out(db, membership, project)
    db.commit()
    return out


@router.delete("/{project_id}/people/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_person(
    project_id: uuid.UUID, user_id: uuid.UUID, membership: Editor, user: CurrentUser, db: Db,
) -> None:
    service.remove_person(db, user, membership, project_id, user_id)
    db.commit()
