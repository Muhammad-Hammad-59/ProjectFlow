"""The demo seed script: its safety checks, what it creates, and that a failure saves nothing."""
import datetime as dt
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select

from app.db.models import (
    ActivityLog,
    Dependency,
    Membership,
    Notification,
    Project,
    ProjectMember,
    Task,
    User,
    Workspace,
)
from app.db.session import SessionLocal
from app.notifications.late import check_late
from app.workload.schemas import WorkloadQuery
from app.workload.service import workload
from scripts import seed
from tests.api_fixtures import PASSWORD


@pytest.fixture
def demo(monkeypatch):
    """A slug and email domain of its own, so it can't clash with a real demo. Deletes only those."""
    tag = uuid.uuid4().hex[:8]
    monkeypatch.setattr(seed, "SLUG", f"demo-{tag}")
    monkeypatch.setattr(seed, "EMAIL_DOMAIN", f"seed-{tag}.example.com")
    monkeypatch.setenv("SEED_PASSWORD", PASSWORD)
    yield
    with SessionLocal() as db:
        db.execute(delete(Workspace).where(Workspace.slug == seed.SLUG))
        db.execute(delete(User).where(User.email.like(f"%@{seed.EMAIL_DOMAIN}")))
        db.commit()


def saved_count() -> tuple[int, int]:
    with SessionLocal() as db:
        return (db.scalar(select(func.count()).select_from(Workspace).where(Workspace.slug == seed.SLUG)),
                db.scalar(select(func.count()).select_from(User).where(User.email.like(f"%@{seed.EMAIL_DOMAIN}"))))


@pytest.mark.parametrize(("password", "args"), [
    (None, ["--yes"]), ("short", ["--yes"]), (PASSWORD, []),
])
def test_refuses_without_password_or_yes(demo, monkeypatch, capsys, password, args):
    if password is None:
        monkeypatch.delenv("SEED_PASSWORD")
    else:
        monkeypatch.setenv("SEED_PASSWORD", password)
    assert seed.main(args) == 2
    assert saved_count() == (0, 0)
    out = capsys.readouterr()
    assert "postgresql" not in out.out + out.err  # never the URL
    if password == PASSWORD:
        assert "Database: projectflow_test" in out.out


def test_creates_the_demo_and_logs_it(demo):
    assert seed.main(["--yes"]) == 0
    with SessionLocal() as db:
        ws = db.scalar(select(Workspace).where(Workspace.slug == seed.SLUG))
        roles = dict(db.execute(select(User.email, Membership.role)
                                .join(Membership, Membership.user_id == User.id)
                                .where(Membership.workspace_id == ws.id)).all())
        assert roles == {seed.email(k): r for k, _, r in seed.PEOPLE}

        projects = {p.key: p for p in db.scalars(select(Project).where(Project.workspace_id == ws.id))}
        assert projects["APP"].archived_at is not None
        assert projects["WEB"].archived_at is None and projects["OPS"].archived_at is None
        people = {key: dict(db.execute(select(User.email, ProjectMember.role)
                                       .join(ProjectMember, ProjectMember.user_id == User.id)
                                       .where(ProjectMember.project_id == p.id)).all())
                  for key, p in projects.items()}
        assert people["WEB"] == {seed.email("priya"): "manager", seed.email("omar"): "member",
                                 seed.email("victor"): "viewer"}
        assert people["APP"][seed.email("priya")] == "member"
        assert people["OPS"] == {}  # only the admin can see it

        tasks = list(db.scalars(select(Task).where(Task.workspace_id == ws.id)))
        assert {t.status for t in tasks} == {"todo", "in_progress", "in_review", "done"}
        assert {t.priority for t in tasks} == {"low", "medium", "high", "urgent"}
        assert {t.estimate_unit for t in tasks} == {"hours", "days"}
        assert any(t.parent_id for t in tasks) and any(t.owner_id is None for t in tasks)

        # WEB is scheduled from its links and ends after its target, to show the late warning.
        web = projects["WEB"]
        launch = next(t for t in tasks if t.kind == "milestone")
        assert launch.project_id == web.id and launch.is_critical
        assert db.scalar(select(func.count()).select_from(Dependency).where(Dependency.project_id == web.id)) == 9
        assert web.projected_end_date == launch.scheduled_end > web.target_end_date
        held = [t for t in tasks if t.start_no_earlier_than]
        assert [(t.title, t.scheduled_start) for t in held] == [("Set up analytics", dt.date(2026, 12, 10))]

        # Omar's hero section and launch notes overlap on Thu 10 Dec: the Workload's red day.
        admin = db.scalar(select(Membership).join(User, User.id == Membership.user_id)
                          .where(Membership.workspace_id == ws.id, User.email == seed.email("admin")))
        load = workload(db, admin, web.id, WorkloadQuery(start=dt.date(2026, 12, 7), end=dt.date(2026, 12, 20)))
        over = [(r.full_name, c.day, c.hours) for r in load.people for c in r.cells if c.over]
        omar = db.scalar(select(User.full_name).where(User.email == seed.email("omar")))
        assert over == [(omar, dt.date(2026, 12, 10), 16)]

        # The first late check tells Priya that Test waits for the late hero section and footer.
        check_late(db, dt.datetime(2026, 12, 15, 9, tzinfo=dt.UTC))
        late = db.execute(select(User.email, Task.title, Notification.data["due"].astext)
                          .join(User, User.id == Notification.recipient_id)
                          .join(Task, Task.id == Notification.task_id)
                          .where(Notification.workspace_id == ws.id, Notification.type == "predecessor_late")).all()
        assert sorted(late) == [(seed.email("priya"), "Test on mobile browsers", "2026-12-10")] * 2
        db.rollback()

        logged = set(db.scalars(select(ActivityLog.entity_id)
                                .where(ActivityLog.workspace_id == ws.id, ActivityLog.action == "created")))
        assert {t.id for t in tasks} | {p.id for p in projects.values()} <= logged
        assert db.scalar(select(func.count()).select_from(ActivityLog).where(
            ActivityLog.entity_id == projects["APP"].id, ActivityLog.action == "archived")) == 1


def test_running_again_changes_nothing(demo, capsys):
    assert seed.main(["--yes"]) == 0
    with SessionLocal() as db:
        before = db.scalar(select(func.count()).select_from(ActivityLog))
    assert seed.main(["--yes"]) == 1
    assert "already exists" in capsys.readouterr().err
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ActivityLog)) == before
    assert saved_count() == (1, len(seed.PEOPLE))


def test_error_partway_saves_nothing(demo, monkeypatch):
    def fail(*_):
        raise HTTPException(409, "Something went wrong.")

    monkeypatch.setattr(seed._Builder, "archive", fail)  # after people, projects and tasks
    assert seed.main(["--yes"]) == 1
    assert saved_count() == (0, 0)
