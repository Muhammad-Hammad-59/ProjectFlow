"""Scheduling engine: tasks + links + calendar in, dates + slack + critical path out.

Plain Python only. Never import fastapi or sqlalchemy here.
"""
from engine.calendar import Calendar
from engine.graph import CycleError
from engine.models import Link, ScheduleResult, Task, TaskSchedule
from engine.scheduler import schedule
from engine.summary import summarize, working_days_between
from engine.workload import spread_hours

__all__ = [
    "Calendar",
    "CycleError",
    "Link",
    "ScheduleResult",
    "Task",
    "TaskSchedule",
    "schedule",
    "spread_hours",
    "summarize",
    "working_days_between",
]
