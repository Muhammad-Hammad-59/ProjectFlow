"""Comments on tasks, and the @mentions saved from them.

Every write locks the project and the caller's membership with `lock_project()`, plus the
memberships of everyone it mentions, so nobody's access can change during the request. Then
it locks the comment. Lock order: project, memberships in one call, tasks, then comments.

A mention is written in the body as @[<user id>]. Only people who can see the project can be
mentioned. The activity log stores mention ids, never the body: the log is append-only, so a
copied body would keep text that its author edited or deleted.
Never import app/team here.
"""
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.comments.schemas import CommentCreate, CommentOut, CommentPersonOut, CommentUpdate
from app.db.activity import log_activity
from app.db.models import Comment, CommentMention, Membership, Project, Task, User
from app.notifications.send import notify
from app.projects.access import EDIT_TASKS, LockedProject, effective_role, lock_project, saved_role
from app.projects.service import require_active
from app.tasks.reading import get_task

MAX_MENTIONS = 20
MENTION = re.compile(r"@\[([0-9a-fA-F-]{36})\]")
DELETE_ANY = frozenset({"admin", "manager"})  # project roles that can delete other people's comments


# ---------- mentions ----------

def mentioned_ids(body: str) -> list[uuid.UUID]:
    """The different people a body mentions, sorted. Text that isn't a valid id stays plain text.
    409 for too many, before anything is locked."""
    ids = set()
    for match in MENTION.finditer(body):
        try:
            ids.add(uuid.UUID(match.group(1)))
        except ValueError:
            continue
    if len(ids) > MAX_MENTIONS:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"You can mention up to {MAX_MENTIONS} people in one comment.")
    return sorted(ids, key=str)


def _check_mentions(db: Session, locked: LockedProject, ids: Sequence[uuid.UUID]) -> None:
    """Everyone mentioned must be able to see the project, viewers included. Their memberships
    are already locked by `lock_project()`, so this can't change before the request ends."""
    for user_id in ids:
        member = locked.members.get(user_id)
        if member is None or effective_role(member.role, saved_role(db, locked.project.id, user_id)) is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "You can only mention people who can see this project.")


def _saved_mentions(db: Session, comment: Comment) -> list[uuid.UUID]:
    return sorted(db.scalars(select(CommentMention.user_id).where(CommentMention.comment_id == comment.id)),
                  key=str)


def _set_mentions(db: Session, comment: Comment, old: Sequence[uuid.UUID], new: Sequence[uuid.UUID]) -> None:
    gone = set(old) - set(new)
    if gone:
        db.execute(delete(CommentMention).where(CommentMention.comment_id == comment.id,
                                                CommentMention.user_id.in_(gone)))
    db.add_all(CommentMention(comment_id=comment.id, user_id=u) for u in set(new) - set(old))


# ---------- reading ----------

def list_comments(db: Session, task: Task) -> list[Comment]:
    """The task's comments without deleted ones, oldest first. Check access to the task first."""
    return list(db.scalars(select(Comment).where(Comment.task_id == task.id, Comment.deleted_at.is_(None))
                           .order_by(Comment.created_at, Comment.id)))


def caller_role(db: Session, caller: Membership, project: Project) -> str | None:
    return effective_role(caller.role, saved_role(db, project.id, caller.user_id))


def to_out_list(
    db: Session, project: Project, comments: Sequence[Comment], caller_id: uuid.UUID, role: str | None,
) -> list[CommentOut]:
    """Uses one query for authors and one for mentions, however many comments there are."""
    if not comments:
        return []
    author_ids = {c.author_id for c in comments if c.author_id}
    names = {user_id: name for user_id, name in db.execute(
        select(User.id, User.full_name).where(User.id.in_(author_ids)))}
    # Only people still in the workspace: the UI shows the others as "@former member".
    mentions: dict[uuid.UUID, list[CommentPersonOut]] = {}
    for comment_id, user_id, name in db.execute(
        select(CommentMention.comment_id, User.id, User.full_name)
        .join(User, User.id == CommentMention.user_id)
        .join(Membership, (Membership.user_id == User.id) & (Membership.workspace_id == project.workspace_id))
        .where(CommentMention.comment_id.in_([c.id for c in comments]))
        .order_by(User.full_name, User.id)
    ):
        mentions.setdefault(comment_id, []).append(CommentPersonOut(user_id=user_id, full_name=name))

    can_write = project.archived_at is None and role in EDIT_TASKS.roles
    return [CommentOut(
        id=c.id, body=c.body, created_at=c.created_at, edited_at=c.edited_at,
        author=CommentPersonOut(user_id=c.author_id, full_name=names[c.author_id]) if c.author_id in names else None,
        mentions=mentions.get(c.id, []),
        can_edit=can_write and c.author_id == caller_id,
        can_delete=can_write and (c.author_id == caller_id or role in DELETE_ANY),
    ) for c in comments]


# ---------- writing ----------

def _lock(
    db: Session, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, mentions: Sequence[uuid.UUID] = (),
) -> tuple[LockedProject, Task]:
    """The first step of every comment write. Deleting a task also locks the project, so the
    task can't be deleted before this request ends."""
    locked = lock_project(db, caller, project_id, allowed=EDIT_TASKS, also=mentions)
    require_active(locked.project)
    return locked, get_task(db, locked.project, task_id)


def _lock_comment(db: Session, task: Task, comment_id: uuid.UUID) -> Comment:
    comment = db.scalar(
        select(Comment).where(Comment.id == comment_id, Comment.task_id == task.id, Comment.deleted_at.is_(None))
        .with_for_update(key_share=True).execution_options(populate_existing=True))
    if comment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Comment not found")
    return comment


def _log(db: Session, actor: User, task: Task, comment: Comment, action: str, changes: dict[str, Any]) -> None:
    log_activity(db, task.workspace_id, actor, "comment", comment.id, action, changes,
                 project_id=task.project_id, task_id=task.id)


def _notify_mentioned(db: Session, actor: User, task: Task, comment: Comment, ids: Sequence[uuid.UUID]) -> None:
    """Tell people newly mentioned. The key is the comment, so someone whose mention is removed
    and added back isn't told twice. Mentioning yourself tells nobody."""
    notify(db, workspace_id=task.workspace_id, recipients=ids, type="mentioned", actor=actor,
           project_id=task.project_id, task_id=task.id, comment_id=comment.id, dedupe_key=f"mention:{comment.id}")


def _ids(ids: Sequence[uuid.UUID]) -> list[str]:
    return [str(u) for u in ids]


def create_comment(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, data: CommentCreate,
) -> tuple[LockedProject, Comment]:
    ids = mentioned_ids(data.body)
    locked, task = _lock(db, caller, project_id, task_id, ids)
    _check_mentions(db, locked, ids)
    comment = Comment(task_id=task.id, author_id=actor.id, body=data.body)
    db.add(comment)
    db.flush()
    _set_mentions(db, comment, [], ids)
    _log(db, actor, task, comment, "created", {"mentions": {"old": [], "new": _ids(ids)}})
    db.flush()
    _notify_mentioned(db, actor, task, comment, ids)
    return locked, comment


def update_comment(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID,
    comment_id: uuid.UUID, data: CommentUpdate,
) -> tuple[LockedProject, Comment]:
    """Replaces the comment's mentions with the ones in the new body."""
    ids = mentioned_ids(data.body)
    locked, task = _lock(db, caller, project_id, task_id, ids)
    comment = _lock_comment(db, task, comment_id)
    if comment.author_id != actor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only edit your own comments.")
    _check_mentions(db, locked, ids)
    if comment.body == data.body:
        return locked, comment
    old = _saved_mentions(db, comment)
    comment.body, comment.edited_at = data.body, datetime.now(UTC)
    _set_mentions(db, comment, old, ids)
    changes: dict[str, Any] = {"edited": True}
    if old != ids:
        changes["mentions"] = {"old": _ids(old), "new": _ids(ids)}
    _log(db, actor, task, comment, "updated", changes)
    db.flush()
    _notify_mentioned(db, actor, task, comment, sorted(set(ids) - set(old), key=str))
    return locked, comment


def delete_comment(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, comment_id: uuid.UUID,
) -> None:
    """Soft delete: the comment disappears from the list. Its mention rows stay with it."""
    locked, task = _lock(db, caller, project_id, task_id)
    comment = _lock_comment(db, task, comment_id)
    if comment.author_id != actor.id and locked.role not in DELETE_ANY:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't delete this comment.")
    old = _saved_mentions(db, comment)
    comment.deleted_at = datetime.now(UTC)
    _log(db, actor, task, comment, "deleted", {"mentions": {"old": _ids(old), "new": []}} if old else {})
    db.flush()
