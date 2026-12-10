"""Comment routes. Everyone who can see the project can read a task's comments (AnyMember).
Admins and the project's managers and members can add them: `Editor` only refuses workspace
viewers, and the service checks the caller's role in the project and who wrote the comment."""
import uuid

from fastapi import APIRouter, status

from app.auth.deps import CurrentUser
from app.comments import service
from app.comments.schemas import CommentCreate, CommentOut, CommentUpdate
from app.db.models import Comment
from app.db.session import Db
from app.projects.access import LockedProject, get_project
from app.tasks.reading import get_task
from app.workspaces.deps import AnyMember, Editor

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments", tags=["comments"],
)


def _out(db: Db, locked: LockedProject, comment: Comment, user: CurrentUser) -> CommentOut:
    return service.to_out_list(db, locked.project, [comment], user.id, locked.role)[0]


@router.get("")
def list_comments(project_id: uuid.UUID, task_id: uuid.UUID, membership: AnyMember, db: Db) -> list[CommentOut]:
    """Oldest first, without deleted comments."""
    project = get_project(db, membership, project_id)
    task = get_task(db, project, task_id)
    role = service.caller_role(db, membership, project)
    return service.to_out_list(db, project, service.list_comments(db, task), membership.user_id, role)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_comment(
    project_id: uuid.UUID, task_id: uuid.UUID, data: CommentCreate, membership: Editor, user: CurrentUser, db: Db,
) -> CommentOut:
    locked, comment = service.create_comment(db, user, membership, project_id, task_id, data)
    out = _out(db, locked, comment, user)
    db.commit()
    return out


@router.patch("/{comment_id}")
def update_comment(
    project_id: uuid.UUID, task_id: uuid.UUID, comment_id: uuid.UUID, data: CommentUpdate,
    membership: Editor, user: CurrentUser, db: Db,
) -> CommentOut:
    """Only the author can edit a comment."""
    locked, comment = service.update_comment(db, user, membership, project_id, task_id, comment_id, data)
    out = _out(db, locked, comment, user)
    db.commit()
    return out


@router.delete("/{comment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_comment(
    project_id: uuid.UUID, task_id: uuid.UUID, comment_id: uuid.UUID, membership: Editor, user: CurrentUser, db: Db,
) -> None:
    """The author, an admin or one of the project's managers."""
    service.delete_comment(db, user, membership, project_id, task_id, comment_id)
    db.commit()
