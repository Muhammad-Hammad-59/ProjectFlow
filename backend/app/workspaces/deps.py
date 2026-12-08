"""Who may touch a workspace. Every workspace route goes through one of these.

    AnyMember  read routes: any member, any role
    Editor     project and task writes: admins, managers and members; viewers get 403.
               It only refuses workspace viewers, and never gives permission to change
               a project or its tasks. That depends on the caller's role in the project:
               see `lock_project` in app/projects/access.py.
    Inviter    invite management routes: admins and managers. The team service
               also limits managers to member and viewer invites.
    Admin      settings, role changes, removing people and creating projects: admins only

These read the caller's role before the request waits for any lock. Services check it
again, with the same `require_...` functions, after `lock_caller` or `lock_memberships`
in app/workspaces/service.py. `lock_project` does both for project and task writes.
"""
import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.auth.deps import CurrentUser
from app.db.models import Membership
from app.db.session import Db

EDIT_ROLES = frozenset({"admin", "manager", "member"})
INVITER_ROLES = frozenset({"admin", "manager"})


def require_member(membership: Membership | None) -> Membership:
    """404 (not 403) for outsiders, so ids don't leak."""
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    return membership


def get_membership(workspace_id: uuid.UUID, user: CurrentUser, db: Db) -> Membership:
    """The caller's membership."""
    return require_member(db.get(Membership, (workspace_id, user.id)))


def require_editor(membership: Annotated[Membership, Depends(get_membership)]) -> Membership:
    """Viewers can never change anything; this is the server-side check that enforces it."""
    if membership.role not in EDIT_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Viewers can't make changes")
    return membership


def require_inviter(membership: Annotated[Membership, Depends(get_membership)]) -> Membership:
    if membership.role not in INVITER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins and managers can manage invites")
    return membership


def require_admin(membership: Annotated[Membership, Depends(get_membership)]) -> Membership:
    if membership.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only workspace admins can change these settings")
    return membership


AnyMember = Annotated[Membership, Depends(get_membership)]
Editor = Annotated[Membership, Depends(require_editor)]
Inviter = Annotated[Membership, Depends(require_inviter)]
Admin = Annotated[Membership, Depends(require_admin)]
