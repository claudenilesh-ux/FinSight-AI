# The time limits of the worker's jobs, in one place (spec 04 R8, spec 05 R15).
#
# The three jobs (jobs/documents.py, jobs/indexing.py and jobs/agent.py) and worker.py
# read these. This file imports only the settings and one pool constant, never a job
# module, so the job modules can import it without an import loop.

from ai.settings import read_settings
from jobs.settings import JobSettings
from pdf.parallel import WARM_UP_SECONDS

# How many jobs one worker runs at once (worker.py, max_jobs).
JOBS_AT_ONCE = 4
# The most time the database steps of one job may take together: loading the row,
# counting the try, and saving the result or the failure.
DATABASE_WORK_SECONDS = 30
# arq keeps its lock on a running job 10 seconds longer than the longest timeout.
ARQ_LOCK_EXTRA_SECONDS = 10
# The most one embedding request of the index job may take, all its attempts together.
# The index job also waits this long, at most, for requests still running after its
# own timeout (jobs/indexing.py).
BATCH_DEADLINE_SECONDS = 90
# Extra room in the index job's arq timeout.
INDEX_MARGIN_SECONDS = 30
# The most one tool call of the memo agent may take: one search with its query
# embedding (spec 07, R13).
AGENT_TOOL_SECONDS = 30
# Extra room in the agent job's arq timeout.
AGENT_MARGIN_SECONDS = 30


# The most time a reading job waits for its reading turn: as long as every other job
# of the worker may read (3 x JOB_TIMEOUT_SECONDS).
def most_turn_wait_seconds(job_timeout_seconds: float) -> float:
    other_jobs = JOBS_AT_ONCE - 1
    return other_jobs * job_timeout_seconds


# arq's own timeout for the reading job. Only a backstop: it must never fire before the
# job has finished by its own rules, because arq then fails the job without a retry.
# One job may: wait for its reading turn (at most 3 x JOB_TIMEOUT_SECONDS), read
# (at most JOB_TIMEOUT_SECONDS), start a pool up to twice (before the read, when an
# earlier start failed, and after a failed read; at most WARM_UP_SECONDS each) and
# do its database steps (at most DATABASE_WORK_SECONDS).
def arq_job_timeout(job_timeout_seconds: float) -> float:
    turn_wait = most_turn_wait_seconds(job_timeout_seconds)
    own_read = job_timeout_seconds
    # Two pool starts: one before the read (when an earlier start failed) and one
    # replacement after a failed read (review round 4).
    pool_starts = 2 * WARM_UP_SECONDS
    return turn_wait + own_read + pool_starts + DATABASE_WORK_SECONDS


# arq's own timeout for the index job. The job never waits for its turn (it leaves at
# once when the turn is busy), so it covers: its own embedding time (INDEX_TIMEOUT_SECONDS),
# the wait for requests still running after a timeout (at most one batch deadline),
# the database steps and a margin. 750 s at the default of 600.
def arq_index_timeout(index_timeout_seconds: float) -> float:
    return index_timeout_seconds + BATCH_DEADLINE_SECONDS + DATABASE_WORK_SECONDS + INDEX_MARGIN_SECONDS


# arq's own timeout for the agent job (spec 07, R13). The loop checks its time limit
# only between steps, so one step can start just before the limit: it covers the agent's
# own time (AGENT_TIMEOUT_SECONDS), one more model call (LLM_DEADLINE_SECONDS), one tool
# call, the database steps and a margin. 300 + 60 + 30 + 30 + 30 = 450 s at the defaults.
def arq_agent_timeout(agent_timeout_seconds: float, llm_deadline_seconds: float) -> float:
    one_more_step = llm_deadline_seconds + AGENT_TOOL_SECONDS
    return agent_timeout_seconds + one_more_step + DATABASE_WORK_SECONDS + AGENT_MARGIN_SECONDS


# The deadline of one model call (LLM_DEADLINE_SECONDS), read from the AI settings.
def llm_deadline_seconds() -> float:
    return read_settings().deadline_seconds


# How long arq's lock on a running job lasts. arq uses one value for every job of the
# worker: the longest function timeout plus 10 seconds. While it lasts, no other worker
# takes the job. 760 s at the defaults: max(570, 750, 450) + 10.
def worker_lock_seconds(settings: JobSettings) -> float:
    reading = arq_job_timeout(settings.job_timeout_seconds)
    indexing = arq_index_timeout(settings.index_timeout_seconds)
    agent = arq_agent_timeout(settings.agent_timeout_seconds, llm_deadline_seconds())
    longest = max(reading, indexing, agent)
    return longest + ARQ_LOCK_EXTRA_SECONDS
