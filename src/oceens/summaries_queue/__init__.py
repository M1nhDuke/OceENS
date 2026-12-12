"""Progress of the summaries queue, and how long a survey still waits.

The one place that knows how the `summaries` table works as a queue: which
rows are pending, done or failed, the order the daemon takes them in, and how
long a job takes. Its callers (the three dashboards) and the daemon only ask.

The number it holds (docs/design.md): 45 waiting jobs finish in about 15 min,
and in at most about 1 h 30.
"""

import math

from sqlmodel import case, func, select

from oceens.models import Summary

# Measured on 25 Sep 2026: a job's `metadata_text` gave 18.6 s (docs/design.md).
SECONDS_PER_JOB = 20
# The daemon gives up on the provider after this, and the job counts as failed.
REQUEST_TIMEOUT_SECONDS = 120
# How long the daemon sleeps when it found the queue empty.
POLL_INTERVAL_SECONDS = 30

PENDING = 0
DONE = 200

__all__ = [
    "POLL_INTERVAL_SECONDS",
    "REQUEST_TIMEOUT_SECONDS",
    "next_pending",
    "progress",
]


def next_pending(session):
    """The job the daemon processes next: the oldest pending one."""
    return session.exec(
        select(Summary)
        .where(Summary.http_status == PENDING)
        .order_by(Summary.summary_id)
    ).first()


def progress(session):
    """Each survey's summaries: counts, whether finished, and minutes left.

    Returns `{survey_id: {...}}` with `summaries_count`, `summaries_done`,
    `summaries_error`, `finished`, `minutes_left` (typical) and
    `minutes_left_worst` (every job hits the timeout). A survey waits for every
    job queued before its last one, whatever survey they belong to: the
    daemon is one process, one job at a time.
    """
    rows = session.exec(
        select(
            Summary.survey_id,
            func.count(Summary.summary_id),
            func.count(Summary.summary_text),
            func.sum(case((Summary.http_status.in_([PENDING, DONE]), 0), else_=1)),
            func.max(case((Summary.http_status == PENDING, Summary.summary_id))),
        ).group_by(Summary.survey_id)
    ).all()
    pending_ids = session.exec(
        select(Summary.summary_id)
        .where(Summary.http_status == PENDING)
        .order_by(Summary.summary_id)
    ).all()

    surveys = {}
    for survey_id, count, done, errors, last_pending_id in rows:
        # Jobs the daemon runs before this survey's last one is written.
        ahead = sum(1 for i in pending_ids if i <= last_pending_id) if last_pending_id else 0
        surveys[survey_id] = {
            "summaries_count": count,
            "summaries_done": done,
            "summaries_error": errors or 0,
            "finished": ahead == 0,
            "minutes_left": math.ceil(ahead * SECONDS_PER_JOB / 60),
            "minutes_left_worst": math.ceil(
                (POLL_INTERVAL_SECONDS + ahead * REQUEST_TIMEOUT_SECONDS) / 60
            )
            if ahead
            else 0,
        }
    return surveys
