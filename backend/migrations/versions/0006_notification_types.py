"""notification types: add task_moved and invite_accepted

Plan F sends two notifications the initial schema didn't allow: "your tasks moved"
(after a saved change recalculates the plan) and "your invite was accepted".
This replaces the check on notifications.type with the old list plus those two.

The downgrade deletes notifications of the two new types, then restores the old
check. Downgrading loses those notifications.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = ("task_assigned", "mentioned", "predecessor_late", "task_overdue", "project_late", "invited", "role_changed")
NEW = (*OLD, "task_moved", "invite_accepted")


def _check(types: tuple[str, ...]) -> str:
    return f"type IN ({', '.join(repr(t) for t in types)})"


def upgrade() -> None:
    op.drop_constraint(op.f('notifications_type_valid'), 'notifications', type_='check')
    op.create_check_constraint(op.f('notifications_type_valid'), 'notifications', _check(NEW))


def downgrade() -> None:
    op.execute("DELETE FROM notifications WHERE type IN ('task_moved', 'invite_accepted')")
    op.drop_constraint(op.f('notifications_type_valid'), 'notifications', type_='check')
    op.create_check_constraint(op.f('notifications_type_valid'), 'notifications', _check(OLD))
