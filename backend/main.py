# This is the starting point of the API. It creates the app and connects the routes.
#
# Where to find things:
#   routes/        the web addresses ("endpoints") the web app calls
#   validations/   the rules for data coming in and the shape of data going out
#   pdf/           opening PDFs and finding figures in their text
#   calculations/  loan payments and ratios
#   jobs/          the queue and the background jobs: reading pages (spec 04), the
#                  search index (spec 05), the memo agent (spec 07) and the
#                  multi-agent review (spec 08a)
#   ai/            the language model: gateway, prompts, number check
#   agents/        the memo agent: its loop, tools, safeguards and claim checks (spec 07),
#                  and the review's graph of agents and its critic (spec 08a)
#   rag/           chunks, the search of a case's documents (spec 05) and answers to
#                  questions with citations (spec 06)
#   rate_limits/   how many requests one visitor may send in a minute (spec 14a)
#   graph/         the knowledge graph of a case, built from the analysis (spec 13b)
#   database/      the connection and the tables
#   migrations/    the history of table changes
#   tests/         the automated tests
#
# New to this project? Read the files in this order:
#   1. routes/cases.py              the simplest endpoints
#   2. validations/cases.py         the rules for a new case
#   3. database/tables.py           what we save
#   4. routes/documents.py          what happens when a PDF is uploaded
#   5. pdf/reader.py                how we get the text out of it
#   6. pdf/figures.py               how we find the figures in that text
#   7. calculations/ratios.py       how we turn the figures into results

import logging

from fastapi import FastAPI, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import ObjectDeletedError

from ai.settings import read_settings, warn_if_prompts_folder_changed
from analysis_cache import cache_is_on

# Imported by name, so tests can replace main.database_is_reachable.
from database.connection import DATABASE_DOWN_ERRORS, database_is_reachable
from jobs.queue import JobQueue
from observability import metrics, tracing
from rate_limits.settings import check_rate_limit_settings
from routes.agent_runs import router as agent_runs_router
from routes.ask import router as ask_router
from routes.audit import router as audit_router
from routes.cases import router as cases_router
from routes.common import (
    database_down_answer,
    deleted_row_answer,
    refused_row_answer,
    validation_error_answer,
)
from routes.corrections import router as corrections_router
from routes.documents import router as documents_router
from routes.explanations import router as explanations_router
from routes.graph import router as graph_router
from routes.memos import router as memos_router
from routes.metrics import count_requests, read_queue_depth
from routes.metrics import router as metrics_router
from routes.rate_limit import limit_requests
from routes.review_runs import router as review_runs_router
from routes.search import router as search_router
from routes.trends import router as trends_router

# Check the language model settings now. A wrong value (for example LLM_PROVIDER=olama)
# stops the API at start with a clear message, instead of failing later in a request.
read_settings()
# The same for the rate limits (spec 14a) and the saved analysis (spec 15a).
check_rate_limit_settings()
cache_is_on()


# Show the info lines of the ai package (one line per model call, spec 03 R7) in the
# server output. Uvicorn only sets up its own "uvicorn" loggers, and Python's default
# level is WARNING, so without this the "model call" lines would never appear.
def show_ai_log_lines() -> None:
    ai_logger = logging.getLogger("ai")
    ai_logger.setLevel(logging.INFO)
    # Add the handler only once, even if this file is imported again.
    if not ai_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s: %(message)s"))
        ai_logger.addHandler(handler)
    # The lines still go up to the root logger, which has no handler of its own when
    # uvicorn runs, so nothing is printed twice. Tests read them there with caplog.


show_ai_log_lines()

# Spec 11d: a wrong TRACING or TRACING_URL stops the start, like the other settings.
# With TRACING=on, the API's spans go to Jaeger as service "finsight-api".
tracing.set_up_tracing("finsight-api")

# One WARNING at start when LLM_PROMPTS_FOLDER points at another prompts folder
# (spec 09a, R12: only the eval gate's proof does that).
warn_if_prompts_folder_changed(logging.getLogger("ai.settings"))

# Create the web application. Uvicorn runs this "app" object.
# Spec 11d: FastAPI's own OpenTelemetry support is switched off. It would record the
# query string (a search question); our middleware makes the HTTP span instead.
API_TELEMETRY = {"tracing": False, "metrics": False, "logs": False}
app = FastAPI(
    title="FinSight AI",
    version="1.0.0",
    telemetry=API_TELEMETRY,
)
# A 422 that repeats a wrong value UTF-8 cannot hold (a lone surrogate) is still a 422.
app.add_exception_handler(RequestValidationError, validation_error_answer)
# When the database does not work, every endpoint answers 503 "Please try again in a minute".
for database_error in DATABASE_DOWN_ERRORS:
    app.add_exception_handler(database_error, database_down_answer)
# A case deleted while another request works on it gives a 404, never a 500 (spec 19).
app.add_exception_handler(IntegrityError, refused_row_answer)
app.add_exception_handler(ObjectDeletedError, deleted_row_answer)
# Add the endpoints from the routes folder.
app.include_router(cases_router)
# Spec 13a: how each figure moved over the years.
app.include_router(trends_router)
# Spec 13b: the knowledge graph of a case.
app.include_router(graph_router)
app.include_router(documents_router)
# Spec 17: figures the analyst enters by hand.
app.include_router(corrections_router)
app.include_router(explanations_router)
app.include_router(search_router)
app.include_router(ask_router)
app.include_router(agent_runs_router)
app.include_router(review_runs_router)
app.include_router(memos_router)
# Spec 02b: the audit log of a case.
app.include_router(audit_router)
# Spec 11c: GET /metrics for Prometheus, every request counted, and the queue depth
# read from Redis on each scrape.
app.include_router(metrics_router)
# Spec 14a: too many requests from one visitor get 429. The middleware added last runs
# first, so count_requests also counts the refused ones.
app.middleware("http")(limit_requests)
app.middleware("http")(count_requests)
metrics.watch_queue_depth(read_queue_depth)


# Checks that the API is running and can reach the database and the queue (Redis).
# A monitor reads the status code: 200 means working, 503 means "not available".
# Only the database decides the code: without the queue, uploads still work and wait
# as "queued", so a down queue gives 200 with "queue": "unreachable".
@app.get("/health")
def health_check(queue: JobQueue) -> JSONResponse:
    queue_state = "unreachable"
    if queue.queue_is_reachable():
        queue_state = "ok"

    if database_is_reachable():
        body = {
            "status": "ok",
            "service": "finsight-ai",
            "database": "ok",
            "queue": queue_state,
        }
        return JSONResponse(body, status_code=status.HTTP_200_OK)
    # The reason is in the server log, not here: it can name the host or the user.
    body = {
        "status": "error",
        "service": "finsight-ai",
        "database": "unreachable",
        "queue": queue_state,
    }
    return JSONResponse(body, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


# Shows which version of the API is running.
@app.get("/version")
def get_version():
    return {"version": "1.0.0", "stage": "dev"}
