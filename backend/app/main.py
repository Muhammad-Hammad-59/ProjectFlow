"""FastAPI app: wires every feature router together. Run with `uv run fastapi dev app/main.py`.

Every router uses an `/api/...` prefix because the Next.js proxy forwards `/api/*` unchanged.
"""
import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.activity.router import router as activity_router
from app.auth.router import router as auth_router
from app.comments.router import router as comments_router
from app.config import get_settings
from app.dashboard.router import router as dashboard_router
from app.db.session import get_engine
from app.notifications.late import run_every
from app.notifications.router import router as notifications_router
from app.projects.router import router as projects_router
from app.scheduling.router import router as scheduling_router
from app.tasks.router import router as tasks_router
from app.team.router import public as invitations_router
from app.team.router import router as team_router
from app.workload.router import router as workload_router
from app.workspaces.router import router as workspaces_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Runs the daily late check in the background while the API is up (LATE_CHECK_MINUTES, 0 = off)."""
    minutes = get_settings().late_check_minutes
    task = asyncio.create_task(run_every(minutes)) if minutes > 0 else None
    yield
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="ProjectFlow", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(workspaces_router)
app.include_router(team_router)
app.include_router(invitations_router)
app.include_router(projects_router)
app.include_router(tasks_router)
app.include_router(comments_router)
app.include_router(scheduling_router)
app.include_router(workload_router)
app.include_router(dashboard_router)
app.include_router(activity_router)
app.include_router(notifications_router)


@app.get("/health")
def health(engine: Annotated[Engine, Depends(get_engine)]):
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "error", "database": "unreachable"})
    return {"status": "ok", "database": "ok"}
