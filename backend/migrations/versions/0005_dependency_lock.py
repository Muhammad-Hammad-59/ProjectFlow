"""dependency loop trigger: lock the project with FOR NO KEY UPDATE

The loop trigger locked the project with FOR UPDATE. That lock also blocks the
KEY SHARE lock every new activity_log row takes on its project, so a link
request could deadlock with a role change that is logging for the same project
while waiting for a task the link request holds.

FOR NO KEY UPDATE is the lock lock_project() already holds. It still makes link
inserts in one project wait for each other, so the loop search sees links the
other transaction committed, but it lets log rows through.

The downgrade restores FOR UPDATE. No data changes in either direction.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------- trigger function ----------

# The body is the same as 0001's except for the lock strength. CREATE OR REPLACE
# keeps the trigger pointing at it, so the trigger itself isn't recreated.
FUNCTION = r"""CREATE OR REPLACE FUNCTION prevent_dependency_cycle() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    loop_path uuid[];
BEGIN
    -- serialise link changes per project (READ COMMITTED: the query below
    -- takes a fresh snapshot after the lock, so it sees committed links)
    PERFORM 1 FROM projects WHERE id = NEW.project_id FOR %s;

    -- can the new successor already reach the new predecessor?
    WITH RECURSIVE reach(task_id, path) AS (
        SELECT d.successor_id, ARRAY[NEW.successor_id, d.successor_id]
          FROM dependencies d
         WHERE d.predecessor_id = NEW.successor_id
        UNION ALL
        SELECT d.successor_id, r.path || d.successor_id
          FROM reach r
          JOIN dependencies d ON d.predecessor_id = r.task_id
         WHERE NOT d.successor_id = ANY (r.path)
    )
    SELECT path INTO loop_path FROM reach WHERE task_id = NEW.predecessor_id LIMIT 1;

    IF loop_path IS NOT NULL THEN
        RAISE EXCEPTION 'dependency would create a loop'
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'dependencies_no_cycle',
                  DETAIL = array_to_string(NEW.predecessor_id || loop_path, ' -> ');
    END IF;
    RETURN NEW;
END;
$$;"""


def upgrade() -> None:
    op.execute(FUNCTION % "NO KEY UPDATE")


def downgrade() -> None:
    op.execute(FUNCTION % "UPDATE")
