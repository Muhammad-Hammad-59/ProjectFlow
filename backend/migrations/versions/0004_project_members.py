"""project members: each person has their own role in each project

project_managers becomes project_members, with a role: manager, member or viewer.

WARNING: the upgrade deletes rows for anyone who isn't a workspace manager now.
They give no access today, but converting them would make those people project
managers.

WARNING: the downgrade LOSES every project role except managers who are also
workspace managers now, because the old table can't store the others.
Upgrading again doesn't bring them back.

The trigger checks a row when it's added or changed. Changing someone's
workspace role later doesn't change their rows, so permission checks must also
check their current workspace role.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------- trigger functions ----------

REQUIRE_PROJECT_ROLE = r"""CREATE OR REPLACE FUNCTION require_project_role() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    workspace_role text;
BEGIN
    -- FOR SHARE makes a role change or removal at the same moment wait for this
    -- row, or makes this wait for it and then read the new role.
    SELECT m.role INTO workspace_role
      FROM memberships m
     WHERE m.workspace_id = NEW.workspace_id AND m.user_id = NEW.user_id
       FOR SHARE;
    -- NULL means no membership. Admins have full access without a project role.
    IF workspace_role IS NULL
       OR workspace_role = 'admin'
       OR (workspace_role = 'viewer' AND NEW.role IS DISTINCT FROM 'viewer')
    THEN
        RAISE EXCEPTION 'user % cannot have the project role % in workspace %',
            NEW.user_id, NEW.role, NEW.workspace_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'project_members_role';
    END IF;
    RETURN NEW;
END;
$$;"""

# Copied from 0003, for the downgrade.
REQUIRE_MANAGER_ROLE = r"""CREATE OR REPLACE FUNCTION require_manager_role() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    member_role text;
BEGIN
    -- FOR SHARE makes a role change or removal at the same moment wait for this
    -- assignment, or makes this wait for it and then read the new role.
    SELECT m.role INTO member_role
      FROM memberships m
     WHERE m.workspace_id = NEW.workspace_id AND m.user_id = NEW.user_id
       FOR SHARE;
    -- IS DISTINCT FROM also refuses someone with no membership (NULL).
    IF member_role IS DISTINCT FROM 'manager' THEN
        RAISE EXCEPTION 'user % is not a manager in workspace %', NEW.user_id, NEW.workspace_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'project_managers_role';
    END IF;
    RETURN NEW;
END;
$$;"""


# ---------- helpers ----------

def _lock(table: str) -> None:
    """Stop role changes until the migration finishes, or one could leave an old row behind.

    The app deletes assignments before it changes a membership. Locking in the
    same order avoids a deadlock.
    """
    op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE memberships IN SHARE MODE")


def _delete_unless_workspace_manager(table: str) -> None:
    op.execute(
        f"DELETE FROM {table} p WHERE NOT EXISTS ("
        "SELECT 1 FROM memberships m WHERE m.workspace_id = p.workspace_id "
        "AND m.user_id = p.user_id AND m.role = 'manager')"
    )


def _rename(old: str, new: str) -> None:
    op.rename_table(old, new)
    for name in ('pkey', 'project_fkey', 'member_fkey'):
        op.execute(f"ALTER TABLE {new} RENAME CONSTRAINT {old}_{name} TO {new}_{name}")
    op.execute(f"ALTER INDEX {old}_member_idx RENAME TO {new}_member_idx")


# ---------- migration ----------

def upgrade() -> None:
    """Upgrade schema. Deletes rows that give no access today."""
    _lock('project_managers')
    _delete_unless_workspace_manager('project_managers')
    op.execute("DROP TRIGGER project_managers_require_role ON project_managers")
    op.execute("DROP FUNCTION require_manager_role()")
    _rename('project_managers', 'project_members')
    # Everyone left is a manager. The default only fills their rows: new rows must say the role.
    op.add_column('project_members', sa.Column('role', sa.Text(), nullable=False, server_default='manager'))
    op.alter_column('project_members', 'role', server_default=None)
    op.create_check_constraint(
        op.f('project_members_role_valid'), 'project_members', "role IN ('manager', 'member', 'viewer')",
    )
    op.execute(REQUIRE_PROJECT_ROLE)
    op.execute(
        "CREATE TRIGGER project_members_require_role BEFORE INSERT OR UPDATE ON project_members "
        "FOR EACH ROW EXECUTE FUNCTION require_project_role()"
    )


def downgrade() -> None:
    """Downgrade schema. LOSES every role except managers who are also workspace managers."""
    _lock('project_members')
    op.execute("DELETE FROM project_members WHERE role <> 'manager'")
    _delete_unless_workspace_manager('project_members')
    op.execute("DROP TRIGGER project_members_require_role ON project_members")
    op.execute("DROP FUNCTION require_project_role()")
    op.drop_constraint(op.f('project_members_role_valid'), 'project_members', type_='check')
    op.drop_column('project_members', 'role')
    _rename('project_members', 'project_managers')
    op.execute(REQUIRE_MANAGER_ROLE)
    op.execute(
        "CREATE TRIGGER project_managers_require_role BEFORE INSERT OR UPDATE ON project_managers "
        "FOR EACH ROW EXECUTE FUNCTION require_manager_role()"
    )
