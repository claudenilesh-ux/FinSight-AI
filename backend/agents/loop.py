# The agent loop (spec 07, R3 to R6, R14, R15, R20).
#
# A plain Python loop: before each step it checks the limits (time, steps, tokens),
# asks the model for ONE action through the gateway, runs the tool, saves the step, and
# checks for progress. Every run ends with exactly one stop reason.
#
#   1. load the run (it is "queued")
#   2. mark it "running"
#   3. pre-check: no ratio has a value -> "no_ratio_value", no model call
#   4. repeat: limits -> model -> tool -> save -> progress
#   5. on "completed", the memo is created with the run's end (one transaction)
#
# The model never touches the database or a number: it picks a tool and its arguments,
# and Python does the rest. No database connection is held while the model works.

import logging
import time
from dataclasses import dataclass, field, replace
from uuid import UUID

from sqlalchemy.orm import Session

from agents.claims import SECTIONS
from agents.problem_codes import problem_codes, summary_problems
from agents.prompt_data import PROMPT_NAME, StepState, build_step_data
from agents.redaction import stored_arguments
from agents.step_span import step_span, step_span_attributes
from agents.safeguards import REPEATS_BEFORE_STOP, RunLimits, repeated_call_result
from agents.store import RunInfo, RunTotals, StepRecord, end_run, load_run, mark_running, save_step
from agents.tools import (
    next_step,
    AgentAction,
    RunContext,
    ToolOutcome,
    check_action,
    run_tool,
    validated_arguments,
)
from ai.gateway import (
    ANSWER_CHECK_FAILED,
    CaseBudgetExceededError,
    ModelQuotaUsedUpError,
    ModelOutputError,
    ModelUnavailableError,
    generate,
)
from ai.providers import Embedder, Provider
from database.connection import engine
from database.tables import AGENT_STOP_REASONS, CaseRow
from routes.cases import analyse_case

logger = logging.getLogger("ai.agent")

# The same list as the database check (database/tables.py), so the two never differ.
STOP_REASONS = list(AGENT_STOP_REASONS)

STOP_MESSAGES = {
    "completed": "The memo is drafted.",
    "finished_incomplete": "The agent finished before all three sections were accepted.",
    "no_ratio_value": (
        "No ratio could be calculated from this case's documents, "
        "so there is nothing to review yet."
    ),
    "step_budget": "The agent used all the steps it was allowed.",
    "no_progress": "The agent made no progress in three steps in a row.",
    "repeated_tool_call": "The agent repeated the same tool call.",
    "timeout": "The agent ran out of time.",
    "token_budget": "The agent used its whole token budget.",
    "model_unavailable": "The language model could not be reached.",
    "case_budget": "This case has used its daily model budget. Try again tomorrow.",
    "model_quota": "The language model's daily quota is used up. Try again tomorrow.",
    "model_output_unusable": "The language model did not give a usable action.",
    "queue_unavailable": "The job queue could not be reached.",
    "interrupted": "The run was interrupted (the worker stopped). Start a new run.",
    "error": "Something went wrong in the run. Start a new run.",
    # The multi-agent review (spec 08a, R30).
    "agent_stopped": "An agent of the review stopped before it finished.",
    "critic_rounds": "The critic refused the memo draft three times.",
}

# The most tokens the model may write in one action (Ollama's num_predict).
AGENT_ANSWER_TOKENS = 700


# The clock of the time limit. Tests replace it with a fake clock.
def now() -> float:
    return time.monotonic()


@dataclass
class Run:
    """Everything the loop keeps while one run goes on."""

    info: RunInfo
    context: RunContext
    limits: RunLimits
    started_real: float  # time.monotonic() at the start, for the log line's seconds
    history: list = field(default_factory=list)
    last_result: dict | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    model: str | None = None
    prompt_version: str | None = None


# ---------- Saving and logging ----------


def milliseconds_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


# The copy of a step that is saved in the trace: a refused draft loses its claim texts
# (spec 10b, R10).
def stored_step(step: StepRecord) -> StepRecord:
    arguments = stored_arguments(step.tool, step.arguments, step.outcome)
    return replace(step, arguments=arguments)


# Counts the step, saves it with the run's counts, adds it to the history and logs it.
def record_step(run: Run, step: StepRecord) -> None:
    run.limits.record_step(step.progress)
    step_span_attributes(step.tool, step.outcome)
    totals = RunTotals(
        steps_used=run.limits.steps_used,
        step_budget=run.limits.step_budget,
        tokens_in=run.tokens_in,
        tokens_out=run.tokens_out,
        model=run.model,
        prompt_version=run.prompt_version,
    )
    save_step(run.info.id, stored_step(step), totals)
    # The history keeps the model's own arguments: the next prompt is built from it.
    run.history.append(
        {
            "step": step.step_number,
            "tool": step.tool,
            "arguments": step.arguments,
            "outcome": step.outcome,
            "summary": step.summary,
        }
    )
    # Never the arguments, claims, page text or a search query (R20); a refused
    # step's problems only as fixed codes (problem_codes.py).
    logger.info(
        "agent step: run_id=%s trace_id=%s step=%d tool=%s outcome=%s progress=%s "
        "tokens_in=%d tokens_out=%d latency_ms=%d problems=%s",
        run.info.id,
        run.info.trace_id,
        step.step_number,
        step.tool,
        step.outcome,
        step.progress,
        step.tokens_in,
        step.tokens_out,
        step.latency_ms,
        problem_codes(summary_problems(step.summary)),
    )


def log_run_end(
    case_id, run_id, trace_id, reason: str, run: Run | None, started_real: float
) -> None:
    totals = None
    if run is not None:
        totals = RunTotals(
            steps_used=run.limits.steps_used,
            step_budget=run.limits.step_budget,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
            model=run.model,
            prompt_version=run.prompt_version,
        )
    seconds = time.monotonic() - started_real
    write_run_line(case_id, run_id, trace_id, reason, totals, seconds)


# The one "agent run:" line of a run, of either kind (spec 08a, R30). The review's job
# and the sweep call it with the totals read from the run row. totals is None for a run
# that never started its steps.
def write_run_line(
    case_id,
    run_id,
    trace_id,
    reason: str,
    totals: RunTotals | None,
    seconds: float,
    kind: str = "single",
    stopped_agent: str | None = None,
    resumes: int | None = None,
) -> None:
    status = "stopped"
    if reason == "completed":
        status = "completed"
    if totals is None:
        totals = RunTotals(steps_used=0, step_budget=0, tokens_in=0, tokens_out=0)
    message = (
        "agent run: case_id=%s run_id=%s trace_id=%s status=%s stop_reason=%s steps=%d "
        "step_budget=%d tokens_in=%d tokens_out=%d seconds=%.1f model=%s prompt=%s "
        "kind=%s stopped_agent=%s"
    )
    values = [
        case_id,
        run_id,
        trace_id,
        status,
        reason,
        totals.steps_used,
        totals.step_budget,
        totals.tokens_in,
        totals.tokens_out,
        seconds,
        totals.model,
        totals.prompt_version,
        kind,
        stopped_agent,
    ]
    # A review run's line ends with its resumes (spec 08b, R15). Single runs and the
    # callers that pass none keep their exact line.
    if resumes is not None:
        message = message + " resumes=%d"
        values.append(resumes)
    logger.info(message, *values)


# ---------- Starting ----------


# Step 3: the case's analysis. True when at least one ratio has a value.
def any_ratio_has_value(case_id: UUID) -> bool:
    with Session(engine) as session:
        analysis = analyse_case(case_id, session)
    for ratio in analysis.ratios:
        if ratio.value is not None:
            return True
    return False


def start_run(info: RunInfo, embedder: Embedder, timeout_seconds: float) -> Run:
    with Session(engine) as session:
        case = session.get(CaseRow, info.case_id)
        if case is None:
            raise LookupError("The case of the run does not exist.")
        company_name = case.company_name
        currency = case.currency
        has_loan_months = case.loan_months is not None
    context = RunContext(
        case_id=info.case_id,
        trace_id=info.trace_id,
        embedder=embedder,
        company_name=company_name,
        currency=currency,
        has_loan_months=has_loan_months,
    )
    limits = RunLimits(started_seconds=now(), timeout_seconds=timeout_seconds)
    limits.step_budget = info.step_budget
    return Run(info=info, context=context, limits=limits, started_real=time.monotonic())


# ---------- One step ----------


def accepted_in_order(run: Run) -> list[str]:
    accepted = []
    for section in SECTIONS:
        if section in run.context.accepted_sections:
            accepted.append(section)
    return accepted


def step_state(run: Run) -> StepState:
    return StepState(
        company_name=run.context.company_name,
        currency=run.context.currency,
        has_loan_months=run.context.has_loan_months,
        step_budget=run.limits.step_budget,
        steps_used=run.limits.steps_used,
        sections_accepted=accepted_in_order(run),
        known_ratios=run.context.known_ratios,
        known_figures=run.context.known_figures,
        known_pages=run.context.known_pages,
        history=run.history,
        last_result=run.last_result,
    )


# The model gave no usable action: the step is saved with the error's tokens and attempts.
def record_model_error(run: Run, step_number: int, reason: str, error, started: float) -> None:
    run.tokens_in = run.tokens_in + error.tokens_in
    run.tokens_out = run.tokens_out + error.tokens_out
    step = StepRecord(
        step_number=step_number,
        tool=None,
        arguments=None,
        outcome="model_error",
        progress=False,
        summary={"error": reason},
        tokens_in=error.tokens_in,
        tokens_out=error.tokens_out,
        attempts=error.attempts,
        latency_ms=milliseconds_since(started),
    )
    record_step(run, step)
    run.last_result = None


# Asks the model for the next action. Returns the action, or the stop reason when the
# model could not give one.
def ask_model(run: Run, provider: Provider, step_number: int, started: float):
    tokens = run.tokens_in + run.tokens_out
    data = build_step_data(step_state(run))
    try:
        result = generate(
            PROMPT_NAME,
            data,
            AgentAction,
            case_id=str(run.info.case_id),
            trace_id=run.info.trace_id,
            check=check_action,
            provider=provider,
            check_result=ANSWER_CHECK_FAILED,
            token_budget=run.limits.tokens_left(tokens),
            answer_tokens=AGENT_ANSWER_TOKENS,
        )
    except CaseBudgetExceededError as error:
        # Before ModelUnavailableError, which it is a kind of: the case used its daily
        # token budget (spec 11b), so the run names that instead of "not reached".
        record_model_error(run, step_number, "case_budget", error, started)
        return "case_budget"
    except ModelQuotaUsedUpError as error:
        # Also before ModelUnavailableError: the provider's daily quota is used up.
        record_model_error(run, step_number, "model_quota", error, started)
        return "model_quota"
    except ModelUnavailableError as error:
        record_model_error(run, step_number, "model_unavailable", error, started)
        return "model_unavailable"
    except ModelOutputError as error:
        record_model_error(run, step_number, "model_output_unusable", error, started)
        return "model_output_unusable"

    run.tokens_in = run.tokens_in + result.tokens_in
    run.tokens_out = run.tokens_out + result.tokens_out
    if run.model is None:
        run.model = result.model
        run.prompt_version = result.prompt_version
    return result


# A step that ran no tool: "finish", a repeated call or the call that stops the run.
def plain_step(
    step_number: int, tool: str, arguments: dict, outcome: str, summary: dict, result, started
) -> StepRecord:
    return StepRecord(
        step_number=step_number,
        tool=tool,
        arguments=arguments,
        outcome=outcome,
        progress=False,
        summary=summary,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        attempts=result.attempts,
        latency_ms=milliseconds_since(started),
    )


# One step of the loop. Returns a stop reason, or None to go on.
def one_step(run: Run, provider: Provider) -> str | None:
    # R5 (a) to (c), before the model call.
    stop = run.limits.budget_stop(now(), run.tokens_in + run.tokens_out)
    if stop is not None:
        return stop

    step_number = run.limits.steps_used + 1
    started = time.monotonic()
    result = ask_model(run, provider, step_number, started)
    if isinstance(result, str):
        return result

    action = result.output
    arguments = validated_arguments(action)

    if action.tool == "finish":
        accepted = accepted_in_order(run)
        summary = {"sections_accepted": accepted}
        step = plain_step(step_number, "finish", arguments, "ok", summary, result, started)
        record_step(run, step)
        if len(accepted) == len(SECTIONS):
            return "completed"
        return "finished_incomplete"

    # R6: the same call a third time ends the run before anything runs.
    key = RunLimits.call_key(action.tool, arguments)
    seen = run.limits.seen_count(key)
    if seen >= REPEATS_BEFORE_STOP:
        summary = {"stop_reason": "repeated_tool_call"}
        step = plain_step(step_number, action.tool, arguments, "stopped", summary, result, started)
        record_step(run, step)
        return "repeated_tool_call"

    if seen == 1:
        # The second identical call is not run: the model is told to use the first result.
        first = run.limits.first_step(key)
        # Also say what to do instead, in fixed words (Gemini retest, 2026-12-24).
        result_for_model = repeated_call_result(first)
        result_for_model["next_step"] = next_step(run.context)
        outcome = ToolOutcome(
            result=result_for_model,
            summary={"error": "repeated_call", "first_step": first},
            outcome="repeated",
            progress_keys=[],
        )
        progress = False
    else:
        with Session(engine) as session:
            outcome = run_tool(session, run.context, action)
        progress = run.limits.is_progress(outcome.progress_keys)

    run.limits.record_call(key, step_number)
    step = StepRecord(
        step_number=step_number,
        tool=action.tool,
        arguments=arguments,
        outcome=outcome.outcome,
        progress=progress,
        summary=outcome.summary,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        attempts=result.attempts,
        latency_ms=milliseconds_since(started),
    )
    record_step(run, step)
    run.last_result = outcome.result

    # R5 (d), after the step.
    return run.limits.progress_stop()


# The memo's sections in the fixed order (R15).
def memo_sections(run: Run) -> list:
    sections = []
    for section in SECTIONS:
        claims = run.context.accepted_sections[section]
        sections.append({"section": section, "claims": claims})
    return sections


def steps_until_stop(run: Run, provider: Provider) -> str:
    while True:
        # A run out of budget ends before a step span opens, so the trace shows
        # only real steps (one agent.step per step, spec 11d R8).
        stop = run.limits.budget_stop(now(), run.tokens_in + run.tokens_out)
        if stop is not None:
            return stop
        step_number = run.limits.steps_used + 1
        with step_span(run.info.id, step_number):
            reason = one_step(run, provider)
        if reason is not None:
            return reason


# ---------- The whole run ----------


# Steps 3 to 5: the pre-check, the steps, and the end (with the memo on "completed").
def run_to_end(run: Run, provider: Provider) -> str:
    if not any_ratio_has_value(run.info.case_id):
        end_run(run.info.id, "no_ratio_value")
        return "no_ratio_value"
    reason = steps_until_stop(run, provider)
    if reason == "completed":
        end_run(run.info.id, reason, memo_sections(run))
    else:
        end_run(run.info.id, reason)
    return reason


# Runs one queued agent run to its end and returns its stop reason.
# The job (jobs/agent.py) calls it in a thread, only for a "queued" run.
def run_agent(run_id: UUID, provider: Provider, embedder: Embedder, timeout_seconds: float) -> str:
    started_real = time.monotonic()
    info = load_run(run_id)
    if info is None:
        logger.error("agent run not found: run_id=%s", run_id)
        return "error"
    if info.status != "queued" or not mark_running(run_id):
        # The job handles a run that is not queued (R17); nothing is changed here.
        logger.warning("agent run not queued: run_id=%s status=%s", run_id, info.status)
        if info.stop_reason is not None:
            return info.stop_reason
        return "interrupted"

    run = None
    try:
        run = start_run(info, embedder, timeout_seconds)
        reason = run_to_end(run, provider)
    except Exception as error:
        # Only the type of the error: its message could hold document text.
        logger.error(
            "agent run failed: run_id=%s trace_id=%s error=%s",
            run_id,
            info.trace_id,
            type(error).__name__,
        )
        reason = "error"
        end_after_error(run_id, info.trace_id)

    log_run_end(info.case_id, run_id, info.trace_id, reason, run, started_real)
    return reason


# Ends the run with "error". If even that fails (the database is down), the sweep
# ends it later as "interrupted".
def end_after_error(run_id: UUID, trace_id: str) -> None:
    try:
        end_run(run_id, "error")
    except Exception as error:
        logger.error(
            "agent run could not be ended: run_id=%s trace_id=%s error=%s",
            run_id,
            trace_id,
            type(error).__name__,
        )
