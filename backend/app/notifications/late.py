"""The daily late check: tell the owner of each open task that waits for a late one.

A task is late when it's open, not deleted, in an active project, and its saved end is before
today in its workspace's time zone. Only direct successors are told: further down the chain
their own predecessor isn't late yet, and "your tasks moved" covers them when dates change.

It runs every hour (app/main.py) and from `scripts/late_check.py`. Each (predecessor,
successor, end date) is sent once, by its `dedupe_key`, so running it again, from two servers
at once, or by hand changes nothing. If the predecessor's end moves and it's late again, that's
a new date and a new notification. It reads without locks: a task finished at the same moment
may still send one, and its text ("was due ...") stays true.
"""
import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.db.models import Dependency, Project, Task, Workspace
from app.db.session import SessionLocal
from app.notifications.send import notify

log = logging.getLogger(__name__)


def local_today(timezone: str, now: datetime) -> date:
    """The date in the workspace's time zone. An unknown zone counts as UTC (the default),
    so one bad value can't stop the check for every workspace."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("Unknown workspace time zone %r; using UTC", timezone)
        zone = ZoneInfo("UTC")
    return now.astimezone(zone).date()


def check_late(db: Session, now: datetime) -> int:
    """Send what's due at `now` (an aware datetime) and return how many pairs were late. The
    caller commits. Pairs already sent are skipped by the database, so the count can be higher
    than the rows added."""
    before, after = aliased(Task), aliased(Task)
    # No time zone is more than a day ahead of UTC, so anything late anywhere ends before this.
    latest = now.date() + timedelta(days=1)
    rows = db.execute(
        select(before.id, before.scheduled_end, after.id, after.owner_id, after.project_id,
               after.workspace_id, Workspace.timezone)
        .join(Dependency, Dependency.predecessor_id == before.id)
        .join(after, after.id == Dependency.successor_id)
        .join(Project, Project.id == before.project_id)
        .join(Workspace, Workspace.id == before.workspace_id)
        .where(before.deleted_at.is_(None), before.status != "done", before.scheduled_end < latest,
               after.deleted_at.is_(None), after.status != "done", after.owner_id.is_not(None),
               Project.archived_at.is_(None), Project.is_template.is_(False))
        .order_by(before.id, after.id)
    ).all()
    late = 0
    for before_id, end, after_id, owner, project_id, workspace_id, timezone in rows:
        if end >= local_today(timezone, now):
            continue
        late += 1
        notify(db, workspace_id=workspace_id, recipients=[owner], type="predecessor_late", actor=None,
               project_id=project_id, task_id=after_id,
               data={"predecessor_id": str(before_id), "due": end.isoformat()},
               dedupe_key=f"late:{before_id}:{after_id}:{end.isoformat()}")
    return late


# ---------- running it ----------

def run_once() -> int:
    """One check in its own transaction, at the current time."""
    with SessionLocal() as db:
        late = check_late(db, datetime.now(UTC))
        db.commit()
    return late


async def run_every(minutes: int) -> None:
    """Started by the API (app/main.py). Hourly runs reach each workspace soon after its own
    midnight, whatever its time zone. A failed run is logged and tried again next time: it
    never stops the API."""
    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            log.exception("Late check failed; trying again in %s minutes", minutes)
        await asyncio.sleep(minutes * 60)
