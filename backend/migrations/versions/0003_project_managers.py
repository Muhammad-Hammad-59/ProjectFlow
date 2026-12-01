"""project managers: who manages which project

WARNING: the downgrade LOSES all project manager assignments. Upgrading again
creates an empty table.

A row can only be added for someone whose workspace role is manager. Changing
their role later doesn't delete their rows: the team service does that, and
permission checks also require the manager role.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------- trigger function ----------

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


# ---------- migration ----------

def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'project_managers',
        sa.Column('workspace_id', sa.UUID(), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.PrimaryKeyConstraint('project_id', 'user_id', name='project_managers_pkey'),
        sa.ForeignKeyConstraint(
            ['workspace_id', 'project_id'], ['projects.workspace_id', 'projects.id'],
            name='project_managers_project_fkey', ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['workspace_id', 'user_id'], ['memberships.workspace_id', 'memberships.user_id'],
            name='project_managers_member_fkey', ondelete='CASCADE',
        ),
    )
    op.create_index('project_managers_member_idx', 'project_managers', ['workspace_id', 'user_id'])
    op.execute(REQUIRE_MANAGER_ROLE)
    op.execute(
        "CREATE TRIGGER project_managers_require_role BEFORE INSERT OR UPDATE ON project_managers "
        "FOR EACH ROW EXECUTE FUNCTION require_manager_role()"
    )


def downgrade() -> None:
    """Downgrade schema. LOSES all project manager assignments."""
    op.execute("DROP TRIGGER project_managers_require_role ON project_managers")
    op.execute("DROP FUNCTION require_manager_role()")
    op.drop_table('project_managers')
