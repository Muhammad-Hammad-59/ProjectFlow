"""The role dependencies in app/workspaces/deps.py, checked directly (no database needed)."""
import uuid

import pytest
from fastapi import HTTPException

from app.db.models import Membership
from app.workspaces.deps import require_admin, require_editor, require_inviter


def membership(role: str) -> Membership:
    return Membership(workspace_id=uuid.uuid4(), user_id=uuid.uuid4(), role=role)


@pytest.mark.parametrize("role", ["admin", "manager", "member"])
def test_editor_allows_everyone_but_viewers(role):
    m = membership(role)
    assert require_editor(m) is m


def test_editor_refuses_viewers():
    with pytest.raises(HTTPException) as e:
        require_editor(membership("viewer"))
    assert e.value.status_code == 403


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_inviter_allows_admins_and_managers(role):
    m = membership(role)
    assert require_inviter(m) is m


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_inviter_refuses_members_and_viewers(role):
    with pytest.raises(HTTPException) as e:
        require_inviter(membership(role))
    assert e.value.status_code == 403


def test_admin_allows_admins():
    m = membership("admin")
    assert require_admin(m) is m


@pytest.mark.parametrize("role", ["manager", "member", "viewer"])
def test_admin_refuses_everyone_else(role):
    with pytest.raises(HTTPException) as e:
        require_admin(membership(role))
    assert e.value.status_code == 403
