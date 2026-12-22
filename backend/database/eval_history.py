# The eval history (spec 09a): evals/run.py saves each run here, in the app database.
#
# run.py is not the API, so it gets its own small engine for one write: NullPool keeps
# no connection open afterwards, and connect_timeout=5 gives up quickly when the
# database does not answer. The whole run is saved in one transaction: either the run
# and all its scores are saved, or nothing is.
#
# The gate does not read these tables: it compares with the file evals/baseline.json.
# These tables are the history, for trends and a later eval page.

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from database.tables import EvalRunRow, EvalScoreRow

ALEMBIC_CONFIG_FILE = Path(__file__).parents[1] / "alembic.ini"
CONNECT_TIMEOUT_SECONDS = 5
# The most one statement may take, in milliseconds, so a locked table never hangs a run.
STATEMENT_TIMEOUT_MILLISECONDS = 10000


# A fresh engine for one job. The caller disposes of it.
def new_engine(database_url: str) -> Engine:
    return create_engine(
        database_url,
        poolclass=NullPool,
        connect_args={
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MILLISECONDS}",
        },
    )


# The newest migration in backend/migrations (there is one head).
def newest_revisions() -> set[str]:
    scripts = ScriptDirectory.from_config(Config(ALEMBIC_CONFIG_FILE))
    return set(scripts.get_heads())


# True when the database has every migration, so the eval tables exist.
# False when it is behind, or cannot be reached (run.py then stops before any suite).
def is_at_head(database_url: str) -> bool:
    engine = new_engine(database_url)
    try:
        with engine.connect() as connection:
            current = set(MigrationContext.configure(connection).get_current_heads())
    except SQLAlchemyError:
        return False
    finally:
        engine.dispose()
    return current == newest_revisions()


# A float as an exact Decimal for a Numeric column. str() keeps 0.7647 as 0.7647
# (Decimal(0.7647) would give 0.76470000000000004859...). NaN and infinity stay
# NaN and Infinity, which the table's checks refuse.
def as_decimal(value: float) -> Decimal:
    return Decimal(str(value))


# Whether a value reached its pass mark; None when there is no pass mark.
def reached_pass_mark(value: Decimal, pass_mark: Decimal | None, higher_is_better: bool) -> bool | None:
    if pass_mark is None:
        return None
    if higher_is_better:
        return value >= pass_mark
    return value <= pass_mark


# The eval_runs row of a results file (the format of spec 09a, "Shared contract").
def run_row(results: dict, gate_result: str | None) -> EvalRunRow:
    return EvalRunRow(
        started_at=datetime.fromisoformat(results["started_at"]),
        finished_at=datetime.fromisoformat(results["finished_at"]),
        duration_seconds=as_decimal(round(results["duration_seconds"], 1)),
        git_commit=results["git_commit"],
        git_dirty=results["git_dirty"],
        provider=results["provider"],
        llm_model=results["llm_model"],
        embedding_model=results["embedding_model"],
        prompt_versions=results["prompt_versions"],
        suites=results["suites"],
        full_run=results["full_run"],
        prompts_folder_default=results["prompts_folder_default"],
        suite_seconds=results["suite_seconds"],
        rows_passed=results["rows_passed"],
        rows_total=results["rows_total"],
        passed=results["passed"],
        gate_result=gate_result,
    )


# The eval_scores row of one metric of the results file.
def score_row(run_id: UUID, metric: dict) -> EvalScoreRow:
    value = as_decimal(metric["value"])
    pass_mark = None
    if metric["pass_mark"] is not None:
        pass_mark = as_decimal(metric["pass_mark"])
    return EvalScoreRow(
        run_id=run_id,
        suite=metric["suite"],
        metric=metric["metric"],
        value=value,
        pass_mark=pass_mark,
        detail=metric["detail"],
        higher_is_better=metric["higher_is_better"],
        passed=reached_pass_mark(value, pass_mark, metric["higher_is_better"]),
    )


# Save one eval run and all its metrics in one transaction. Returns the run's id.
# gate_result is "pass", "fail" or "error", or None when the gate did not run.
# Any error (a bad value, a database that is down) is raised, and nothing is saved.
def record_eval_run(database_url: str, results: dict, gate_result: str | None) -> UUID:
    engine = new_engine(database_url)
    try:
        with Session(engine) as session:
            # begin() commits at the end, or rolls everything back after an error.
            with session.begin():
                run = run_row(results, gate_result)
                session.add(run)
                # Writes the run now, so it has its id for the scores.
                session.flush()
                for metric in results["metrics"]:
                    session.add(score_row(run.id, metric))
                run_id = run.id
    finally:
        engine.dispose()
    return run_id
