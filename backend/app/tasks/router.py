"""Task routes. Everyone who can see the project can read its tasks (AnyMember). Admins and the
project's managers and members can change them: `Editor` only refuses workspace viewers, and
the service checks the caller's role in the project."""
import uuid

from fastapi import APIRouter, status

from app.auth.deps import CurrentUser
from app.db.session import Db
from app.projects.access import get_project
from app.tasks import links, reading, service
from app.tasks.schemas import LinkCreate, TaskCreate, TaskMove, TaskOut, TaskUpdate
from app.workspaces.deps import AnyMember, Editor

router = APIRouter(prefix="/api/workspaces/{workspace_id}/projects/{project_id}/tasks", tags=["tasks"])


@router.get("")
def list_tasks(project_id: uuid.UUID, membership: AnyMember, db: Db) -> list[TaskOut]:
    """All the project's tasks and subtasks, in card order."""
    project = get_project(db, membership, project_id)
    return reading.to_out_list(db, project, reading.list_tasks(db, project))


@router.post("", status_code=status.HTTP_201_CREATED)
def create_task(
    project_id: uuid.UUID, data: TaskCreate, membership: Editor, user: CurrentUser, db: Db,
) -> TaskOut:
    project, task = service.create_task(db, user, membership, project_id, data)
    out = reading.to_out(db, project, task)
    db.commit()
    return out


@router.get("/{task_id}")
def get_task(project_id: uuid.UUID, task_id: uuid.UUID, membership: AnyMember, db: Db) -> TaskOut:
    project = get_project(db, membership, project_id)
    return reading.to_out(db, project, reading.get_task(db, project, task_id))


@router.patch("/{task_id}")
def update_task(
    project_id: uuid.UUID, task_id: uuid.UUID, data: TaskUpdate,
    membership: Editor, user: CurrentUser, db: Db,
) -> TaskOut:
    project, task = service.update_task(db, user, membership, project_id, task_id, data)
    out = reading.to_out(db, project, task)
    db.commit()
    return out


@router.post("/{task_id}/move")
def move_task(
    project_id: uuid.UUID, task_id: uuid.UUID, data: TaskMove,
    membership: Editor, user: CurrentUser, db: Db,
) -> TaskOut:
    """Move a card within its column or to another one."""
    project, task = service.move_task(db, user, membership, project_id, task_id, data)
    out = reading.to_out(db, project, task)
    db.commit()
    return out


@router.post("/{task_id}/links", status_code=status.HTTP_201_CREATED)
def add_link(
    project_id: uuid.UUID, task_id: uuid.UUID, data: LinkCreate,
    membership: Editor, user: CurrentUser, db: Db,
) -> TaskOut:
    """The task will wait for `predecessor_id`. Returns it with its new dates. Other tasks' dates
    and the project's end can change too, so reload them."""
    project, task = links.add_link(db, user, membership, project_id, task_id, data.predecessor_id)
    out = reading.to_out(db, project, task)
    db.commit()
    return out


@router.delete("/{task_id}/links/{predecessor_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_link(
    project_id: uuid.UUID, task_id: uuid.UUID, predecessor_id: uuid.UUID,
    membership: Editor, user: CurrentUser, db: Db,
) -> None:
    """The task no longer waits for `predecessor_id`."""
    links.remove_link(db, user, membership, project_id, task_id, predecessor_id)
    db.commit()


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(project_id: uuid.UUID, task_id: uuid.UUID, membership: Editor, user: CurrentUser, db: Db) -> None:
    """Deletes its subtasks too."""
    service.delete_task(db, user, membership, project_id, task_id)
    db.commit()
