"""Create a demo workspace with people, projects and tasks, for trying the app.

From backend/:  SEED_PASSWORD=... uv run python -m scripts.seed --yes

It goes through the normal services, so the same rules apply and the activity log is
written. Everything is saved in one transaction: an error saves nothing. It never deletes
or changes existing data, and stops if the demo workspace or any demo email already exists.
"""
import argparse
import datetime as dt
import os
import sys
import uuid
from dataclasses import dataclass
from decimal import Decimal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.auth import service as auth_service
from app.auth.schemas import SignupIn
from app.config import get_settings
from app.db.models import Membership, Task, User, Workspace
from app.db.session import SessionLocal
from app.projects import service as projects_service
from app.projects.access import MANAGE_PROJECT, lock_project
from app.projects.schemas import ProjectCreate
from app.tasks import links as tasks_links
from app.tasks import service as tasks_service
from app.tasks.schemas import TaskCreate, TaskUpdate
from app.team import service as team_service
from app.team.schemas import InviteIn
from app.workspaces import service as workspaces_service
from app.workspaces.schemas import HolidayIn, WorkspaceCreate

# Tests change these, so their data never collides with a real demo workspace.
SLUG = "demo"
EMAIL_DOMAIN = "example.com"

# (key, name, workspace role). The admin comes first, because they create the workspace.
PEOPLE = [
    ("admin", "Amina Admin", "admin"),
    ("mona", "Mona Manager", "manager"),
    ("omar", "Omar Member", "member"),
    ("priya", "Priya Member", "member"),
    ("victor", "Victor Viewer", "viewer"),
]


def email(key: str) -> str:
    return f"{key}@{EMAIL_DOMAIN}"


@dataclass
class Seeded:
    workspace_id: uuid.UUID
    user_ids: dict[str, uuid.UUID]
    project_ids: dict[str, uuid.UUID]


# ---------- checks ----------

def password_or_error(raw: str | None) -> str:
    """The sign-up rules decide, so a weak password fails here instead of halfway through."""
    if not raw:
        raise ValueError("Set SEED_PASSWORD first. It is the password for every demo person.")
    try:
        SignupIn(email=email("admin"), password=raw, full_name="Check")
    except ValidationError as err:
        problems = "; ".join(e["msg"] for e in err.errors() if e["loc"] == ("password",))
        raise ValueError(f"SEED_PASSWORD doesn't meet the sign-up rules: {problems}") from None
    return raw


def already_there(db: Session) -> str | None:
    """Say what already exists, or None. Never reuse it: that could mix demo data with real data."""
    if db.scalar(select(Workspace.id).where(Workspace.slug == SLUG)) is not None:
        return f"A workspace with the slug '{SLUG}' already exists."
    taken = db.scalars(select(User.email).where(or_(*(User.email == email(k) for k, _, _ in PEOPLE)))).all()
    if taken:
        return f"These demo emails are already registered: {', '.join(sorted(taken))}."
    return None


# ---------- building the demo ----------

class _Builder:
    """Small wrappers around the services, so the plan in `seed()` stays readable."""

    def __init__(self, db: Session, password: str) -> None:
        self.db, self.password = db, password
        self.users: dict[str, User] = {}
        self.ws_id: uuid.UUID | None = None

    def caller(self, key: str) -> Membership:
        return self.db.get(Membership, (self.ws_id, self.users[key].id))

    def sign_up(self, key: str, name: str) -> None:
        self.users[key] = auth_service.signup(
            self.db, SignupIn(email=email(key), password=self.password, full_name=name))

    def join(self, key: str, role: str) -> None:
        """By invite and accept, like a real person."""
        invite = team_service.create_invitation(
            self.db, self.users["admin"], self.ws_id, InviteIn(email=email(key), role=role))
        team_service.accept(self.db, self.users[key], invite.token)

    def project(self, key: str, name: str, start: dt.date, end: dt.date, people: dict[str, str]) -> uuid.UUID:
        admin = self.users["admin"]
        project = projects_service.create_project(self.db, admin, self.ws_id, ProjectCreate(
            key=key, name=name, start_date=start, target_end_date=end))
        for person, role in people.items():
            projects_service.set_person_role(
                self.db, admin, self.caller("admin"), project.id, self.users[person].id, role)
        return project.id

    def task(self, project_id: uuid.UUID, by: str, title: str, *, owner: str | None = None,
             parent: uuid.UUID | None = None, status: str = "todo", priority: str = "medium",
             estimate: str = "0", unit: str = "days", description: str | None = None,
             kind: str = "task") -> uuid.UUID:
        data = TaskCreate(
            title=title, description=description, parent_id=parent, status=status, priority=priority,
            owner_id=self.users[owner].id if owner else None, estimate=Decimal(estimate), estimate_unit=unit,
            kind=kind,
        )
        _, task = tasks_service.create_task(self.db, self.users[by], self.caller(by), project_id, data)
        return task.id

    def hold(self, project_id: uuid.UUID, by: str, task: uuid.UUID, day: dt.date) -> None:
        """Give `task` a "don't start before" date, like dragging its timeline bar."""
        version = self.db.get(Task, task).version
        tasks_service.update_task(self.db, self.users[by], self.caller(by), project_id, task,
                                  TaskUpdate(version=version, start_no_earlier_than=day))

    def waits(self, project_id: uuid.UUID, by: str, task: uuid.UUID, *before: uuid.UUID) -> None:
        """`task` can't start until every task in `before` is done."""
        for predecessor in before:
            tasks_links.add_link(self.db, self.users[by], self.caller(by), project_id, task, predecessor)

    def archive(self, project_id: uuid.UUID, by: str) -> None:
        locked = lock_project(self.db, self.caller(by), project_id, allowed=MANAGE_PROJECT)
        projects_service.archive_project(self.db, self.users[by], locked.project)


def seed(db: Session, password: str) -> Seeded:
    """Add the demo data to `db` without committing."""
    b = _Builder(db, password)
    for key, name, _ in PEOPLE:
        b.sign_up(key, name)
    admin = b.users["admin"]
    b.ws_id = workspaces_service.create(db, admin, WorkspaceCreate(name="Demo Studio", slug=SLUG)).id
    for key, _, role in PEOPLE[1:]:
        b.join(key, role)
    workspaces_service.add_holiday(db, admin, b.ws_id, HolidayIn(date=dt.date(2026, 12, 25), name="Christmas Day"))

    # Priya manages this one; the workspace viewer can only ever be a viewer. Its tasks wait for
    # each other, and the plan ends Mon 14 Dec, one working day after the target, so the late
    # warning shows. The critical path is Design, the three subtasks, Test, then Launch.
    web = b.project("WEB", "Website relaunch", dt.date(2026, 12, 7), dt.date(2026, 12, 11),
                    {"priya": "manager", "omar": "member", "victor": "viewer"})
    design = b.task(web, "priya", "Design the new homepage", owner="priya", status="done", priority="high",
                    estimate="3", description="Wireframes and the final design, signed off by marketing.")
    build = b.task(web, "priya", "Build the homepage", owner="omar", status="in_progress", priority="urgent")
    header = b.task(web, "omar", "Header and navigation", owner="omar", parent=build, status="done",
                    estimate="6", unit="hours")
    hero = b.task(web, "omar", "Hero section", owner="omar", parent=build, status="in_review",
                  priority="high", estimate="8", unit="hours")
    footer = b.task(web, "omar", "Footer", owner="priya", parent=build, priority="low", estimate="4", unit="hours")
    # With the hero section, 16 hours for Omar on Thu 10 Dec: the Workload's red day.
    notes = b.task(web, "omar", "Write the launch notes", owner="omar", priority="low", estimate="2")
    test = b.task(web, "priya", "Test on mobile browsers", owner="priya", estimate="2")
    analytics = b.task(web, "priya", "Set up analytics", priority="low", estimate="4", unit="hours")  # nobody owns it
    launch = b.task(web, "priya", "Launch", priority="high", kind="milestone")
    # Links join tasks without subtasks, so the build waits through its subtasks, not the parent.
    for part in (header, hero, footer, notes):
        b.waits(web, "omar", part, design)
    # The hero section (Omar) and footer end Thu 10 Dec and aren't done, so from 11 Dec the daily
    # late check tells Priya that Test waits for late work: the bell's demo.
    b.waits(web, "priya", test, header, hero, footer)
    b.waits(web, "priya", launch, test, notes)
    # Inside its slack, so it shows a pin on the timeline without moving the end.
    b.hold(web, "priya", analytics, dt.date(2026, 12, 10))

    # Add everything before archiving: an archived project is read-only.
    # A workspace manager runs this one, and Priya is only a member here.
    app = b.project("APP", "Mobile app v1", dt.date(2026, 9, 1), dt.date(2026, 11, 30),
                    {"mona": "manager", "priya": "member", "victor": "viewer"})
    b.task(app, "mona", "App store listing", owner="priya", status="done", estimate="1")
    push = b.task(app, "mona", "Push notifications", owner="priya", status="in_progress", priority="high")
    b.task(app, "priya", "iOS", owner="priya", parent=push, status="done", estimate="1")
    b.task(app, "priya", "Android", owner="priya", parent=push, estimate="1")
    b.task(app, "mona", "Crash reporting", owner="mona", priority="low", estimate="12", unit="hours")
    b.archive(app, "mona")

    # Nobody is assigned, so only the admin can see it.
    ops = b.project("OPS", "Internal tools", dt.date(2027, 1, 4), dt.date(2027, 3, 31), {})
    b.task(ops, "admin", "Renew the SSL certificates", priority="urgent", estimate="2", unit="hours")

    db.flush()
    return Seeded(b.ws_id, {k: u.id for k, u in b.users.items()}, {"WEB": web, "APP": app, "OPS": ops})


# ---------- command line ----------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a demo workspace. Never deletes data.")
    parser.add_argument("--yes", action="store_true", help="really write to the database named above")
    args = parser.parse_args(argv)

    try:
        password = password_or_error(os.environ.get("SEED_PASSWORD"))
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    # The name only: the URL holds the database password.
    print(f"Database: {make_url(get_settings().database_url).database}")
    if not args.yes:
        print("Nothing was changed. Check the database name, then run again with --yes.")
        return 2

    with SessionLocal() as db:
        problem = already_there(db)
        if problem:
            print(f"{problem} Nothing was changed.", file=sys.stderr)
            return 1
        try:
            seeded = seed(db, password)
        except HTTPException as err:
            # A rule said no, or someone added the same data meanwhile. Closing rolls it all back.
            print(f"Couldn't create the demo: {err.detail} Nothing was changed.", file=sys.stderr)
            return 1
        db.commit()

    print(f"Created workspace '{SLUG}' with {len(seeded.project_ids)} projects.")
    print("Log in as any of these, with the password in SEED_PASSWORD:")
    for key, name, role in PEOPLE:
        print(f"  {email(key):<24} {name} ({role})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
