"""Run the daily late check once: `uv run python -m scripts.late_check`.

The API already runs it every hour (LATE_CHECK_MINUTES). Use this by hand, or from a scheduled
task on a server that sets LATE_CHECK_MINUTES=0. Running it again changes nothing: each late
task is sent once per end date.
"""
import sys

from sqlalchemy.engine import make_url

from app.config import get_settings
from app.notifications.late import run_once


def main() -> int:
    # The name only: the URL holds the database password.
    print(f"Database: {make_url(get_settings().database_url).database}")
    late = run_once()
    print(f"Late check done: {late} waiting task(s) behind a late one. Each is notified only once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
