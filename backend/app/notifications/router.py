"""Notification routes for the bell. Everyone reads and marks only their own, so any member
may use them, viewers included (marking as read changes nothing anyone else sees)."""
import uuid

from fastapi import APIRouter, status

from app.db.session import Db
from app.notifications import service
from app.notifications.schemas import InboxOut, UnreadOut
from app.workspaces.deps import AnyMember

router = APIRouter(prefix="/api/workspaces/{workspace_id}/notifications", tags=["notifications"])


@router.get("")
def inbox(membership: AnyMember, db: Db) -> InboxOut:
    """The latest 20 the caller may see, newest first, and how many are unread."""
    return service.inbox(db, membership)


@router.get("/unread")
def unread(membership: AnyMember, db: Db) -> UnreadOut:
    """Only the count, for the bell's check every minute."""
    return service.unread(db, membership)


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
def mark_all_read(membership: AnyMember, db: Db) -> None:
    service.mark_all_read(db, membership)
    db.commit()


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
def mark_read(notification_id: uuid.UUID, membership: AnyMember, db: Db) -> None:
    service.mark_read(db, membership, notification_id)
    db.commit()
