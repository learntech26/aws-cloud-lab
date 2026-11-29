"""Scheduled jobs: python -m app.jobs reminders
Run as a Kubernetes CronJob (or EventBridge Scheduler -> ECS task as an exercise)."""
import logging
import sys
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from . import cloud
from .db import init_db, session_scope
from .models import Obligation
from .observability import setup_logging

log = logging.getLogger(__name__)


def reminders() -> int:
    today = date.today()
    sent = 0
    with session_scope() as db:
        rows = db.scalars(select(Obligation).where(Obligation.status == "open",
                                                   Obligation.reminded_at.is_(None),
                                                   Obligation.due_date <= today + timedelta(days=180)))
        for o in rows:
            if (o.due_date - today).days > o.remind_days_before:
                continue
            days = (o.due_date - today).days
            when = "today" if days == 0 else (f"in {days} days" if days > 0 else f"{-days} days ago")
            cloud.notify(o.owner_id, f"Duely: {o.title} is due {when}",
                         f"{o.title}\nDue: {o.due_date.isoformat()} ({when})\n"
                         f"What to do: {o.action or 'Review the document.'}")
            o.reminded_at = datetime.now(timezone.utc)
            sent += 1
    log.info("reminders sent", extra={"count": sent})
    return sent


JOBS = {"reminders": reminders}

if __name__ == "__main__":
    setup_logging()
    init_db()
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in JOBS:
        sys.exit(f"usage: python -m app.jobs [{'|'.join(JOBS)}]")
    JOBS[name]()
