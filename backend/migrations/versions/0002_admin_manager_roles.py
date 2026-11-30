"""workspace roles: rename owner to admin, add manager

WARNING: the downgrade LOSES the manager role. Managers, and invites for
managers, become members, and upgrading again does not bring them back.

Only the workspace role changes. A task's owner (tasks.owner_id) is the person
responsible for the task and stays as it is. activity_log is append-only, so
its old rows correctly keep 'owner'.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-29

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------- trigger functions ----------

KEEP_ONE_ADMIN = r"""CREATE OR REPLACE FUNCTION keep_one_admin() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.role = 'admin' AND (TG_OP = 'DELETE' OR NEW.role <> 'admin') THEN
        -- Two transactions could each remove a different admin without seeing
        -- the other's change. Locking the workspace makes the second one wait.
        PERFORM 1 FROM workspaces w WHERE w.id = OLD.workspace_id FOR NO KEY UPDATE;
        IF NOT FOUND THEN
            RETURN NULL;  -- the whole workspace is being deleted
        END IF;
        -- Must be a separate statement: it gets a new snapshot after the wait,
        -- so it sees what the other transaction committed.
        IF NOT EXISTS (
            SELECT 1 FROM memberships m
             WHERE m.workspace_id = OLD.workspace_id
               AND m.role = 'admin'
               AND m.user_id <> OLD.user_id)
        THEN
            RAISE EXCEPTION 'workspace % must keep at least one admin', OLD.workspace_id
                USING ERRCODE = 'check_violation', CONSTRAINT = 'memberships_last_admin';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;"""

# Copied from 0001, for the downgrade.
KEEP_ONE_OWNER = r"""CREATE OR REPLACE FUNCTION keep_one_owner() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.role = 'owner'
       AND (TG_OP = 'DELETE' OR NEW.role <> 'owner')
       AND EXISTS (SELECT 1 FROM workspaces w WHERE w.id = OLD.workspace_id)
       AND NOT EXISTS (
            SELECT 1 FROM memberships m
             WHERE m.workspace_id = OLD.workspace_id
               AND m.role = 'owner'
               AND m.user_id <> OLD.user_id)
    THEN
        RAISE EXCEPTION 'workspace % must keep at least one owner', OLD.workspace_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'memberships_last_owner';
    END IF;
    RETURN NULL;
END;
$$;"""


# ---------- helpers ----------

ROLE_TABLES = ('memberships', 'invitations')


def _drop_role_rules(trigger: str, function: str) -> None:
    op.execute(f"DROP TRIGGER {trigger} ON memberships")
    op.execute(f"DROP FUNCTION {function}()")
    for table in ROLE_TABLES:
        op.drop_constraint(op.f(f'{table}_role_valid'), table, type_='check')


def _add_role_checks(roles: str) -> None:
    for table in ROLE_TABLES:
        op.create_check_constraint(op.f(f'{table}_role_valid'), table, f"role IN ({roles})")


# ---------- migration ----------

def upgrade() -> None:
    """Upgrade schema."""
    # The old trigger would refuse to change the last owner to admin, so it goes first.
    _drop_role_rules('memberships_keep_one_owner', 'keep_one_owner')
    for table in ROLE_TABLES:
        # Every invite, even a used one: the new check covers all rows.
        op.execute(f"UPDATE {table} SET role = 'admin' WHERE role = 'owner'")
    _add_role_checks("'admin', 'manager', 'member', 'viewer'")
    op.execute(KEEP_ONE_ADMIN)
    op.execute(
        "CREATE TRIGGER memberships_keep_one_admin AFTER UPDATE OF role OR DELETE ON memberships "
        "FOR EACH ROW EXECUTE FUNCTION keep_one_admin()"
    )


def downgrade() -> None:
    """Downgrade schema. LOSES the manager role: managers become members."""
    _drop_role_rules('memberships_keep_one_admin', 'keep_one_admin')
    for table in ROLE_TABLES:
        op.execute(f"UPDATE {table} SET role = 'owner' WHERE role = 'admin'")
        op.execute(f"UPDATE {table} SET role = 'member' WHERE role = 'manager'")
    _add_role_checks("'owner', 'member', 'viewer'")
    op.execute(KEEP_ONE_OWNER)
    op.execute(
        "CREATE TRIGGER memberships_keep_one_owner AFTER UPDATE OF role OR DELETE ON memberships "
        "FOR EACH ROW EXECUTE FUNCTION keep_one_owner()"
    )
