"""The number of C1, proved through `oceens.summaries_queue`'s interface.

docs/design.md: one survey makes 45 summary jobs; a job takes about 20 s
(measured), at worst the provider's 120 s timeout, plus one 30 s poll before
the daemon wakes up. So 45 jobs: about 15 min, at worst about 1 h 30.

The fake passed in is the database: an in-memory SQLite, filled here. No clock,
no LLM, no monkeypatching.
"""

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from oceens.models import Summary
from oceens.summaries_queue import progress


def a_queue(*rows):
    """An in-memory database whose `summaries` table holds `rows`, in order."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    for survey_id, http_status in rows:
        session.add(
            Summary(
                survey_id=survey_id,
                http_status=http_status,
                summary_text="<p>ok</p>" if http_status == 200 else None,
            )
        )
    session.commit()
    return session


def test_45_waiting_jobs_take_about_15_min_and_at_most_1_h_30():
    session = a_queue(*[(1, 0)] * 45)

    survey = progress(session)[1]

    assert survey["minutes_left"] == 15
    assert survey["minutes_left_worst"] == 91  # 30 s + 45 × 120 s = 90.5 min
    assert not survey["finished"]


def test_a_survey_waits_for_the_jobs_queued_before_it():
    # 10 programmes click "generate" the same evening: survey 2 is behind survey 1.
    session = a_queue(*[(1, 0)] * 45, *[(2, 0)] * 45)

    surveys = progress(session)

    assert surveys[1]["minutes_left"] == 15
    assert surveys[2]["minutes_left"] == 30


def test_a_survey_is_finished_when_no_job_waits_and_errors_count_as_done():
    session = a_queue((1, 200), (1, 200), (1, 504))

    survey = progress(session)[1]

    assert survey["summaries_count"] == 3
    assert survey["summaries_done"] == 2
    assert survey["summaries_error"] == 1
    assert survey["finished"]
    assert survey["minutes_left"] == 0


def test_a_survey_with_no_summary_is_absent():
    assert progress(a_queue()) == {}
