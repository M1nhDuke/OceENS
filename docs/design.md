# How long a survey's summaries take — the number, and the design it decided

## 1. The requirement, as a number (C1.a)

When a programme manager closes a survey and clicks 🤖 "generate", **all of that survey's
summaries are written within 1 h 30, about 15 min on a normal evening, and the manager can see
how long is left.**

This number came before the design. It decided three things (section 3): one module owns
the queue and the estimate, the daemon takes jobs oldest first, and the dashboard shows the
minutes left instead of only "12/45".

## 2. Where the number comes from (C1.b)

**Assumptions (written down, not given by the product owner: there is no answer on EPF-MDE/OceENS#98):**
- A. A survey has 3 open questions, 12 modules, and on average 1.2 teachers per module. That gives
  3 × 12 × 1.2 ≈ 43 jobs, plus the survey-wide questions: **45 jobs per survey**.
- B. A job takes **about 20 s** on a normal evening. One `metadata_text` measured 18.6 s on
  25 Sep 2026 (EPF-MDE/OceENS#108). *Re-measure: generate the seeded survey's summaries and
  read `metadata_text`, then date the result here.*
- C. On a campaign evening, **10 programmes** click "generate" the same evening.

**Facts in the code:**
| Fact | File and line |
|---|---|
| One job per (module, teacher, question) with answers, inserted as pending (`http_status = 0`) | `src/oceens/routers/summaries.py:94` |
| One daemon process, started next to the web app | `src/oceens/main.py:81` |
| It loops forever, taking **one** job at a time | `src/oceens/summaries_generator_daemon.py:384-386` |
| It gives up on the provider after 120 s, and the job counts as failed | `src/oceens/summaries_queue/__init__.py:20`, used at `summaries_generator_daemon.py:273` |
| When the queue is empty it sleeps 30 s, so a new job can wait 30 s before it starts | `src/oceens/summaries_queue/__init__.py:22` |
| All surveys share the one queue, oldest job first | `src/oceens/summaries_queue/__init__.py:40` |

**The arithmetic:**
- One survey, normal evening: 45 × 20 s = 900 s = **15 min**
- One survey, worst case (every job hits the timeout): 30 s + 45 × 120 s = 5 430 s ≈ **1 h 30**

## 3. The seam that holds the number (C1.c)

`oceens.summaries_queue` (`src/oceens/summaries_queue/__init__.py`), with this interface:
- `progress(session)`: for each survey, the counts, whether it is finished, `minutes_left`
  and `minutes_left_worst`
- `next_pending(session)`: the job the daemon runs next
- `REQUEST_TIMEOUT_SECONDS`, `POLL_INTERVAL_SECONDS`

**What its callers stop knowing:** what `http_status` 0, 200 and the other codes mean; which rows
count as done or failed; the order the daemon takes jobs in; and how long a job takes.

**Why it earns its place: locality.** Before, the same progress query was copied three times in
`routers/pages.py` (the programme-manager, campus-manager and results dashboards). The daemon had
its own idea of which job came next (any pending row, in no stated order), and its own timeout
and poll interval. Now each rule lives in one place:
- Change the timeout, and both the daemon and the worst-case estimate follow.
- Change the order, and the estimate follows.
- Delete the module, and four places each have to count and order again.

Leverage is weaker here. The same interface runs on two databases (the app's SQLite file, and the
tests' in-memory one), but there is only one real implementation.

## 4. The test that proves the number through the interface (C1.d)

`tests/test_summaries_queue.py`. The fake passed in is the database: an in-memory SQLite with
pending `summaries` rows, handed to `progress()` as its session. The test uses no clock, no LLM,
no monkeypatching and no `dependency_overrides`.
- `test_45_waiting_jobs_take_about_15_min_and_at_most_1_h_30`: the number itself (15 min, 91 min)
- `test_a_survey_waits_for_the_jobs_queued_before_it`: assumption C, the shared queue (survey 2 → 30 min)
- `test_a_survey_is_finished_when_no_job_waits_and_errors_count_as_done`

The tests were committed failing first (`498ecc5`); the module came after (`4ac5224`).

**What the test does not catch:** the real job time. It uses 20 s, written in the module, not a
duration measured on production. If the provider gets slower, the estimate keeps saying 15 min.

## 5. Where the design stops holding (C1.e)

**The assumption that breaks it: C, the campaign evening.** With 10 surveys queued on one evening,
the last one waits behind 450 jobs:
- normal evening: 450 × 20 s = 2 h 30, still within "a few hours";
- busy GPU (jobs near 120 s): 30 s + 450 × 120 s ≈ **15 h**.

It breaks when jobs average more than about 25 s and more than 3–4 surveys are queued at once.
That is where the last survey passes 1 h 30.

**What the user sees then:** the 🤖 icon stays "in progress", and its hover text says
"au plus 900 min". Before this change, they saw only "12/45", with no idea how long was left.

**Left out on purpose: a second daemon (parallel jobs).** It would halve the wait, but:
- `next_pending()` does not claim its row, so two daemons would take the same job;
- SQLite takes one writer at a time;
- the LLM provider limits our request rate.

All three would have to change, and the normal evening (2 h 30 for 10 surveys) does not justify
it. What would bring it back: a campaign where the estimate shown passes a few hours.

Also left out: a live estimate from the measured job times (the 20 s is fixed), and retrying
failed jobs.
