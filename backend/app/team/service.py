"""Members, invitations and joining a workspace.

Invite tokens are random and stored only as a sha256 hash, like refresh tokens,
so a leaked database can't be used to join. The raw token is returned once.

Every change except accepting an invite checks the caller's current role again, after
locking: see `lock_memberships` in app/workspaces/service.py.
"""
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, Select, select
from sqlalchemy.orm import Session

from app.auth import security
from app.config import get_settings
from app.db.activity import log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Invitation, Membership, User, Workspace
from app.notifications.send import notify
from app.projects import access
from app.team.schemas import (
    InvitationCreated,
    InvitationOut,
    InviteIn,
    InvitePreview,
    InviteStatus,
    MemberOut,
)
from app.workspaces import service as workspaces_service
from app.workspaces.deps import require_admin, require_inviter, require_member
from app.workspaces.schemas import Role, WorkspaceOut

# The keep_one_admin trigger raises with this constraint name when the last admin
# would leave or be demoted.
LAST_ADMIN = {"memberships_last_admin": "Add another admin first."}
ALREADY_MEMBER = "You are already a member of this workspace"
INVITE_RACE = {"invitations_one_open_idx": "Someone else just invited this person. Reload and try again."}
# Invites a manager may see, create, renew, revoke or replace. Admins may handle all of them.
MANAGER_INVITE_ROLES = frozenset({"member", "viewer"})


# ---------- members ----------

def _member_out(m: Membership, u: User) -> MemberOut:
    return MemberOut(user_id=u.id, full_name=u.full_name, email=u.email, avatar_url=u.avatar_url,
                     role=m.role, joined_at=m.joined_at)


def list_members(db: Session, ws_id: uuid.UUID) -> list[MemberOut]:
    rows = db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == ws_id)
        .order_by(Membership.joined_at)
    ).all()
    return [_member_out(m, u) for m, u in rows]


def _lock_target(db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID) -> Membership:
    """Lock the caller and the person they're changing, and check the caller is still an admin."""
    members = workspaces_service.lock_memberships(db, ws_id, [actor.id, user_id], for_change=True)
    require_admin(require_member(members.get(actor.id)))
    return workspaces_service.target_or_404(members, user_id)


def change_role(db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID, role: Role) -> MemberOut:
    m = _lock_target(db, actor, ws_id, user_id)
    if m.role != role:
        old = m.role
        # Set only if the change affects their projects. It groups all the change's log rows.
        request_id = uuid.uuid4() if {old, role} & {"admin", "viewer"} else None
        # Before the role changes, while their project roles and tasks still match it.
        if role == "admin":  # admins have full access, so they don't need project roles
            access.remove_access(db, actor, ws_id, user_id, request_id=request_id, keep_tasks=True)
        elif old == "admin":
            access.remove_access(db, actor, ws_id, user_id, request_id=request_id)
        elif request_id is not None:  # they're becoming a viewer, or stopping being one
            access.limit_to_viewer(db, actor, ws_id, user_id, request_id=request_id)
        m.role = role
        flush_or_conflict(db, LAST_ADMIN)
        log_activity(db, ws_id, actor, "membership", user_id, "updated", {"role": {"old": old, "new": role}},
                     request_id=request_id)
        # One notification for the workspace role. Project roles it changed aren't told one by one.
        notify(db, workspace_id=ws_id, recipients=[user_id], type="role_changed", actor=actor,
               data={"old": old, "new": role})
    return _member_out(m, db.get(User, user_id))


def remove_member(db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID) -> None:
    m = _lock_target(db, actor, ws_id, user_id)
    role, request_id = m.role, uuid.uuid4()
    # Before the delete. The foreign keys would also remove their project roles and unassign
    # their tasks, but without logging it or increasing the tasks' versions.
    access.remove_access(db, actor, ws_id, user_id, request_id=request_id)
    db.delete(m)
    flush_or_conflict(db, LAST_ADMIN)
    log_activity(db, ws_id, actor, "membership", user_id, "deleted", {"role": role}, request_id=request_id)


# ---------- invitations (admin and manager side) ----------

def _status(inv: Invitation, now: datetime) -> InviteStatus:
    if inv.accepted_at is not None:
        return "accepted"
    if inv.revoked_at is not None:
        return "revoked"
    if inv.expires_at <= now:
        return "expired"
    return "open"


def _inviter_names(db: Session, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {uid: name for uid, name in db.execute(select(User.id, User.full_name).where(User.id.in_(ids)))}


def _to_out(inv: Invitation, inviter_name: str | None) -> InvitationOut:
    return InvitationOut(id=inv.id, email=inv.email, role=inv.role, invited_by_name=inviter_name,
                         created_at=inv.created_at, expires_at=inv.expires_at)


def _can_handle(caller_role: str, invite_role: str) -> bool:
    return caller_role == "admin" or invite_role in MANAGER_INVITE_ROLES


def _require_can_handle(caller_role: str, invite_role: str) -> None:
    if not _can_handle(caller_role, invite_role):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Managers can only manage member and viewer invites")


def _pending(ws_id: uuid.UUID) -> Select[tuple[Invitation]]:
    """Invites not yet accepted or revoked, including expired ones (so they can be renewed)."""
    return select(Invitation).where(Invitation.workspace_id == ws_id, Invitation.accepted_at.is_(None),
                                    Invitation.revoked_at.is_(None))


def _lock_pending(db: Session, ws_id: uuid.UUID, match: ColumnElement[bool]) -> Invitation | None:
    """Lock one pending invite, so it can't be accepted, renewed or revoked at the same moment.

    populate_existing: without it, a row this session already loaded keeps its old values.
    """
    return db.scalar(
        _pending(ws_id).where(match).with_for_update().execution_options(populate_existing=True)
    )


def list_invitations(db: Session, caller_role: str, ws_id: uuid.UUID) -> list[InvitationOut]:
    query = _pending(ws_id).order_by(Invitation.created_at.desc())
    if caller_role != "admin":
        query = query.where(Invitation.role.in_(MANAGER_INVITE_ROLES))
    invs = list(db.scalars(query))
    names = _inviter_names(db, {i.invited_by for i in invs})
    return [_to_out(i, names.get(i.invited_by)) for i in invs]


def _issue(db: Session, actor: User, ws_id: uuid.UUID, email: str, role: str) -> InvitationCreated:
    raw, token_hash = security.new_secret_token()
    inv = Invitation(
        workspace_id=ws_id, email=email, role=role, token_hash=token_hash, invited_by=actor.id,
        expires_at=datetime.now(UTC) + timedelta(days=get_settings().invite_days),
    )
    db.add(inv)
    # Another invite for this email may have been added since we looked. Keep that one;
    # the rollback also undoes our own revoke.
    flush_or_conflict(db, INVITE_RACE)
    db.refresh(inv)
    log_activity(db, ws_id, actor, "invitation", inv.id, "created", {"email": email, "role": role})
    return InvitationCreated(**_to_out(inv, actor.full_name).model_dump(), token=raw)


def create_invitation(db: Session, actor: User, ws_id: uuid.UUID, data: InviteIn) -> InvitationCreated:
    """Make a new link. An older open link for the same email stops working."""
    old = _lock_pending(db, ws_id, Invitation.email == data.email)
    caller = require_inviter(workspaces_service.lock_caller(db, ws_id, actor.id))
    _require_can_handle(caller.role, data.role)
    # Check this after locking: they may have accepted the old invite while we waited.
    existing = db.execute(
        select(User.full_name).join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == ws_id, User.email == data.email)
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{existing} is already a member.")
    if old is not None:
        # Even an expired one: replacing it would revoke an invite the caller can't manage.
        if not _can_handle(caller.role, old.role):
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "This person already has an invite that only an admin can change.")
        # Revoke only the row just checked. Flush now, because the ORM would insert the
        # new invite before this update and break the one-open-invite rule.
        old.revoked_at = datetime.now(UTC)
        log_activity(db, ws_id, actor, "invitation", old.id, "deleted", {"reason": "replaced", "email": old.email})
        db.flush()
    return _issue(db, actor, ws_id, data.email, data.role)


def _pending_or_404(db: Session, actor: User, ws_id: uuid.UUID, inv_id: uuid.UUID) -> Invitation:
    """Lock a pending invite. 404 if there isn't one, 403 if the caller's current role can't manage it."""
    inv = _lock_pending(db, ws_id, Invitation.id == inv_id)
    # First, so someone who just lost access can't learn whether the invite exists.
    caller = require_inviter(workspaces_service.lock_caller(db, ws_id, actor.id))
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invite not found")
    _require_can_handle(caller.role, inv.role)
    return inv


def renew_invitation(db: Session, actor: User, ws_id: uuid.UUID, inv_id: uuid.UUID) -> InvitationCreated:
    """Replace a lost or expired link: the old one is revoked, a new one is issued."""
    inv = _pending_or_404(db, actor, ws_id, inv_id)
    inv.revoked_at = datetime.now(UTC)
    log_activity(db, ws_id, actor, "invitation", inv.id, "deleted", {"reason": "renewed"})
    db.flush()
    return _issue(db, actor, ws_id, inv.email, inv.role)


def revoke_invitation(db: Session, actor: User, ws_id: uuid.UUID, inv_id: uuid.UUID) -> None:
    inv = _pending_or_404(db, actor, ws_id, inv_id)
    inv.revoked_at = datetime.now(UTC)
    log_activity(db, ws_id, actor, "invitation", inv.id, "deleted", {"reason": "revoked", "email": inv.email})


# ---------- joining (invitee side) ----------

def _by_token(db: Session, token: str, *, lock: bool = False) -> Invitation:
    query = select(Invitation).where(Invitation.token_hash == security.hash_token(token))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    inv = db.scalar(query)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This invite link is not valid")
    return inv


def preview(db: Session, token: str) -> InvitePreview:
    inv = _by_token(db, token)
    ws = db.get(Workspace, inv.workspace_id)
    inviter = db.get(User, inv.invited_by) if inv.invited_by else None
    return InvitePreview(
        workspace_id=ws.id, workspace_name=ws.name, inviter_name=inviter.full_name if inviter else None,
        email=inv.email, role=inv.role, status=_status(inv, datetime.now(UTC)), expires_at=inv.expires_at,
    )


def accept(db: Session, user: User, token: str) -> WorkspaceOut:
    inv = _by_token(db, token, lock=True)
    now = datetime.now(UTC)
    match _status(inv, now):
        case "expired":
            raise HTTPException(status.HTTP_410_GONE, "This invite link has expired")
        case "revoked" | "accepted":
            raise HTTPException(status.HTTP_410_GONE, "This invite link is no longer valid")
    if user.email.lower() != inv.email.lower():
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"This invite is for {inv.email}")
    if db.get(Membership, (inv.workspace_id, user.id)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_MEMBER)

    db.add(Membership(workspace_id=inv.workspace_id, user_id=user.id, role=inv.role))
    inv.accepted_at = now
    inv.accepted_by = user.id
    log_activity(db, inv.workspace_id, user, "membership", user.id, "created",
                 {"role": inv.role, "invitation_id": str(inv.id)})
    # The check above can lose a race with a second invite accepted at the same moment.
    flush_or_conflict(db, {"memberships_pkey": ALREADY_MEMBER})
    # Tell whoever sent it, if they're still in the workspace (they can't open it otherwise).
    if inv.invited_by is not None and db.get(Membership, (inv.workspace_id, inv.invited_by)) is not None:
        notify(db, workspace_id=inv.workspace_id, recipients=[inv.invited_by], type="invite_accepted",
               actor=user, data={"role": inv.role}, dedupe_key=f"invite:{inv.id}")
    return workspaces_service.to_out(db.get(Workspace, inv.workspace_id), inv.role)
