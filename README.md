# ProjectFlow

A project management app that knows which tasks wait for others. You add tasks, estimates and
"B can't start until A is done" links. ProjectFlow then works out every start and end date
(skipping weekends and holidays), the critical path, each task's slack, the projected end date
and each person's hours per day, and warns you when the project or a person is in trouble.

## What it does

- **Workspaces and people:** sign up, create a workspace, invite people as admin, manager,
  member or viewer, and give each person a role in each project. Set working days, hours per
  day and holidays.
- **Projects and tasks:** start and target dates; tasks with an owner, status, priority and an
  estimate in days or hours; subtasks with calculated progress; milestones; comments with
  @mentions. Archive and restore projects.
- **Scheduling:** links between tasks, loops refused with an error that names the loop, dates
  calculated by a separate engine, the critical path in red, slack in days, and a preview of
  what moves before a change is saved. The project header warns when the end passes the target.
- **Views:** Board (drag cards between status columns), List (sort and filter, including
  Overdue), Timeline (bars, arrows and the critical path; drag a bar to set "don't start
  before"), and Workload (people by days, red above the day's hours, with Reassign and Move).
- **Teamwork:** an activity log (project, task and workspace history), notifications (assigned,
  mentioned, tasks moved, a task you wait for is late), and a dashboard for each project and
  for the workspace.
- **Permissions are checked on the server.** Viewers can't change anything, even by calling
  the API directly, and people only see the projects they have a role in.

## Stack

| Part | Uses |
| --- | --- |
| `backend/` | Python 3.13, FastAPI, Pydantic, SQLAlchemy, Alembic, PostgreSQL, managed with [uv](https://docs.astral.sh/uv/) |
| `backend/engine/` | The scheduling engine: plain Python, no web or database code, tested with pytest |
| `frontend/` | Next.js 16 (App Router), React 19, TypeScript, Tailwind 4, @dnd-kit |

## Requirements

- PostgreSQL 15 or later, running locally (no Docker needed)
- Python 3.13 and uv
- Node.js 20 or later and npm

## Set up

1. **Create two databases**, one for the app and one for the tests:

   ```sh
   createdb projectflow
   createdb projectflow_test
   ```

2. **Backend settings.** Create `backend/.env`:

   | Setting | Required | Meaning |
   | --- | --- | --- |
   | `DATABASE_URL` | Yes | The app's database, e.g. `postgresql+psycopg://user:password@localhost:5432/projectflow` |
   | `TEST_DATABASE_URL` | For tests | A **separate** database (`projectflow_test`). The tests refuse to run on the app's database |
   | `JWT_SECRET` | Yes | A long random string that signs login tokens |
   | `COOKIE_SECURE` | In production | `true` sends the login cookie over HTTPS only (default `false`) |
   | `ACCESS_TOKEN_MINUTES`, `REFRESH_TOKEN_DAYS` | No | Login lifetimes (default 15 minutes and 30 days) |
   | `INVITE_DAYS` | No | How long an invite link works (default 7) |
   | `LATE_CHECK_MINUTES` | No | How often the API runs the late-task check (default 60; 0 turns it off) |

   Never commit `backend/.env`.

3. **Install and migrate:**

   ```sh
   cd backend
   uv sync
   uv run alembic upgrade head
   cd ../frontend
   npm install
   ```

4. **Optional demo data.** This creates a workspace with the address `demo` and people with
   `@example.com` emails, all with the password you choose. It shows the database name and
   stops unless you add `--yes`. It also stops if the demo already exists, and it never deletes anything.

   ```sh
   cd backend
   SEED_PASSWORD='choose-one' uv run python -m scripts.seed --yes
   ```

## Run

In two terminals:

```sh
cd backend && uv run fastapi dev app/main.py     # API on http://localhost:8000 (docs at /docs)
cd frontend && npm run dev                       # app on http://localhost:3000
```

The frontend forwards `/api/*` to `BACKEND_URL` (default `http://localhost:8000`).

## Test

| What | Command | Notes |
| --- | --- | --- |
| Backend | `cd backend && uv run pytest` | Uses `TEST_DATABASE_URL`; about 20 minutes. `uv run pytest tests/engine` runs the engine only |
| Backend lint | `cd backend && uv run ruff check .` | |
| Frontend lint and build | `cd frontend && npm run lint && npm run build` | |

## Deploy

The live preview runs on Neon (PostgreSQL), Render (the API, from [`render.yaml`](render.yaml))
and Vercel (the app, with Root Directory `frontend` and `BACKEND_URL` set to the API's address).
The app forwards `/api/*` to the API, so the login cookie works without CORS. Two details:
- Start Neon's connection string with `postgresql+psycopg://`.
- Render runs `alembic upgrade head` before each start.

## Folders

```text
backend/
  app/          one package per feature (auth, workspaces, team, projects, tasks and links,
                comments, scheduling, workload, dashboard, activity, notifications), each with
                router.py (HTTP and permissions), service.py (rules and queries), schemas.py
  engine/       the scheduling engine
  migrations/   Alembic migrations
  scripts/      seed, late check
  tests/        pytest
frontend/
  src/app/      pages: (auth), (onboarding) and (app) route groups
  src/components/
  src/lib/      one file per feature: types and API calls
```

## How the dates are worked out

The engine sorts the tasks so each comes after the tasks it waits for (finding any loop). It
then walks forward from the project start to get the earliest dates, and backward from the
project end to get the latest. Slack is the gap between the two, in working days; tasks with no
slack are on the critical path. Estimates in hours become whole working days using the
workspace's hours per day, and milestones take no time. Previews and saves call the same
function, so what you see before saving is what gets saved.
