# One agent of the multi-agent review (spec 08a, R5, R7, R10, R11, R18, R19).
#
#   run_tool_agent()  a statement analyst or the risk analyst: spec 07's loop for one
#                     agent (limits -> model -> tool -> save -> progress), with its own
#                     prompt, its own tools and its own limits
#   run_writer()      the writer: one model call that drafts the whole memo
#   run_critic()      the critic: Python only, checks the draft against the engine
#
# Each function is one EXECUTION of its agent: it inserts an agent_tasks row when it
# starts, saves every step with the agent's name and execution number, and ends the row
# with exactly one stop reason. The graph (agents/review_graph.py) calls them.
#
# This is a smaller copy of spec 07's loop (agents/loop.py), which stays unchanged
# (known gap: some step logic is written twice). No database connection is held while
# a model works: every save opens its own short session.
#
# The lease (spec 08b): every function takes the job's lease as a REQUIRED keyword and
# passes it to every write. A lost lease (LeaseLost: another job owns the run now) is
# never turned into the agent's "error": it leaves the agent at once, without ending
# its task row, and then leaves the graph.
#
# Budgets on resume (spec 08b, S5, M2): a tool agent's token budget and step limit are
# what its earlier executions in this run left. For a first execution they equal
# spec 08a's numbers.

import logging
import time
from dataclasses import dataclass, field, replace
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from agents.claims import SECTIONS, Facts, no_risks_section
from agents.critic import check_memo
from agents.problem_codes import problem_codes, summary_problems
from agents.ready_claims import ready_claims
from agents.review_agents import (
    AGENT_LIMITS,
    AGENT_PROMPTS,
    AGENT_TOOLS,
    ANALYST_FIGURES,
    ANALYST_RATIOS,
    ANALYSTS,
    CRITIC_ROUNDS,
    MOST_PROBLEMS_FOR_WRITER,
    WRITER_ANSWER_TOKENS,
    WRITER_CONTEXT_TOKENS,
    AgentLimits,
)
from agents.redaction import stored_arguments
from agents.review_prompts import build_analyst_data, build_risk_data, build_writer_data
from agents.review_store import (
    Lease,
    LeaseLost,
    end_task,
    risks_refused_before,
    save_review_step,
    start_task,
    steps_spent,
    tokens_spent,
)
from agents.safeguards import REPEATS_BEFORE_STOP, RunLimits, repeated_call_result
from agents.store import StepRecord
from agents.step_span import step_span, step_span_attributes
from agents.tools import (
    ReviewAction,
    review_action_model,
    RunContext,
    ToolNotAllowed,
    ToolOutcome,
    check_action_for,
    risk_lines_of_case,
    run_review_tool,
    validated_review_arguments,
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
from database.tables import CaseRow, DocumentRow, PageRow
from routes.cases import analyse_case
from validations.memos import SectionIn

logger = logging.getLogger("ai.agent")

# The most tokens a tool agent may write in one action (spec 07's AGENT_ANSWER_TOKENS).
TOOL_AGENT_ANSWER_TOKENS = 700

# The tools that end a tool agent when Python accepts what it hands in.
SUBMIT_TOOLS = ["submit_findings", "submit_risks"]


# The clock of the time limits. Tests replace it with a fake clock.
def now() -> float:
    return time.monotonic()


# The writer's answer: the whole draft (R11). Only the shape is checked here; the
# counts and the content are the critic's.
class MemoDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sections: list[SectionIn]


# The gateway's check of a draft. SectionIn already refuses an unknown section name and
# MemoDraft an unknown field; everything else (counts, digits, citations) is the
# critic's job, so the writer is not asked again for it here.
def check_draft_shape(draft: MemoDraft) -> list[str]:
    problems = []
    for section in draft.sections:
        if section.section not in SECTIONS:
            problems.append("a section has an unknown name")
    return problems


@dataclass
class AgentEnd:
    """How one execution of an agent ended."""

    reason: str  # one of AGENT_TASK_STOP_REASONS
    claims: list = field(default_factory=list)  # the accepted claims (as JSON), else []
    pages_read: list = field(default_factory=list)  # [[document_id, page], ...]
    draft: list | None = None  # the writer's sections (as JSON), else None
    problems: list = field(default_factory=list)  # the critic's problems, else []
    # The risk analyst: True when at least one submit_risks was refused on the way, or
    # may have been (an answer after it opened a page could not be read)
    risks_refused: bool = False
    # The pages it opened with get_page, [[document_id, page], ...]: fewer than
    # pages_read, which also has pages seen only as a search result
    pages_opened: list = field(default_factory=list)


@dataclass
class Execution:
    """What one execution of one agent keeps while it goes on."""

    run_id: UUID
    agent: str
    execution: int
    trace_id: str
    limits: RunLimits
    started_real: float  # time.monotonic() at the start, for the log line's seconds
    lease: Lease | None  # the job's lease (None only in spec 08a's direct unit tests)
    history: list = field(default_factory=list)
    last_result: dict | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    claims: list = field(default_factory=list)
    risks_refused: bool = False  # a submit_risks was refused (see AgentEnd)


# ---------- Building an agent's context and limits ----------


# The RunContext of one review agent: the run's case (from the run row, never from the
# state) and the agent's own scope and tools (least privilege, R8).
def agent_context(agent: str, case_id: UUID, trace_id: str, embedder: Embedder) -> RunContext:
    with Session(engine) as session:
        case = session.get(CaseRow, case_id)
        if case is None:
            raise LookupError("The case of the run does not exist.")
        company_name = case.company_name
        currency = case.currency
        has_loan_months = case.loan_months is not None
    context = RunContext(
        case_id=case_id,
        trace_id=trace_id,
        embedder=embedder,
        company_name=company_name,
        currency=currency,
        has_loan_months=has_loan_months,
        allowed_tools=list(AGENT_TOOLS[agent]),
        agent=agent,
    )
    if agent in ANALYSTS:
        context.ratio_names = list(ANALYST_RATIOS[agent])
        context.figure_names = list(ANALYST_FIGURES[agent])
    if agent == "risk_analyst":
        with Session(engine) as session:
            context.risk_lines = risk_lines_of_case(session, context)
    return context


# The agent's time is the smaller of its own seconds and the time left until the run's
# deadline (R7).
#   deadline       the time on this module's clock (now()) when the whole run must end
#   token_budget   the tokens this execution may use (what earlier executions left)
#   most_steps     the steps this execution may use at most (what earlier executions
#                  left); None means the agent's own most_steps
def limits_for(
    limits: AgentLimits, deadline: float, token_budget: int, most_steps: int | None = None
) -> RunLimits:
    if most_steps is None:
        most_steps = limits.most_steps
    # The budget starts at the agent's start value, but never above the steps left.
    step_budget_start = min(limits.step_budget_start, most_steps)
    started = now()
    seconds = min(limits.seconds, deadline - started)
    return RunLimits(
        started_seconds=started,
        timeout_seconds=seconds,
        step_budget_start=step_budget_start,
        most_steps=most_steps,
        token_budget=token_budget,
    )


# What the agent's earlier executions in this run left of its limits (spec 08b, S5,
# M2): (token_budget, most_steps). The tokens and steps of an interrupted execution were
# really spent, so they count. Never below 0.
def budgets_left(limits: AgentLimits, run_id: UUID, agent: str) -> tuple[int, int]:
    token_budget = limits.token_budget - tokens_spent(run_id, agent)
    most_steps = limits.most_steps - steps_spent(run_id, agent)
    if token_budget < 0:
        token_budget = 0
    if most_steps < 0:
        most_steps = 0
    return token_budget, most_steps


# The stop of an execution that has nothing left to spend, before any model call:
# no step left first, then no token left (M5). None means "go on".
def nothing_left_stop(run_limits: RunLimits) -> str | None:
    if run_limits.most_steps <= 0:
        return "step_budget"
    if run_limits.token_budget <= 0:
        return "token_budget"
    return None


# The pages the agent read in this execution, as plain JSON pairs for the state.
#   places  (document_id, page) pairs: context.read_pages or context.opened_pages
def pages_as_json(places) -> list:
    pages = []
    for document_id, page in places:
        pages.append([str(document_id), page])
    return pages


# ---------- Saving and logging ----------


def milliseconds_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


# The copy of a step that is saved in the trace: a refused submit loses its claim texts
# (spec 10b, R10).
def stored_step(step: StepRecord) -> StepRecord:
    arguments = stored_arguments(step.tool, step.arguments, step.outcome)
    return replace(step, arguments=arguments)


# Counts the step, saves it with the run's and the task's counts, adds it to the
# history and logs it. model and prompt_version: of a successful model call, else None.
def record_step(
    ex: Execution, step: StepRecord, model: str | None = None, prompt_version: str | None = None
) -> None:
    ex.limits.record_step(step.progress)
    step_span_attributes(step.tool, step.outcome)
    save_review_step(
        ex.run_id,
        ex.agent,
        ex.execution,
        stored_step(step),
        ex.limits.step_budget,
        model,
        prompt_version,
        lease=ex.lease,
    )
    # The history keeps the model's own arguments: the next prompt is built from it.
    ex.history.append(
        {
            "step": step.step_number,
            "tool": step.tool,
            "arguments": step.arguments,
            "outcome": step.outcome,
            "summary": step.summary,
        }
    )
    # Never the arguments, claims, problems, page text or a search query (R19); a
    # refused step's problems only as fixed codes (problem_codes.py).
    logger.info(
        "agent step: run_id=%s trace_id=%s agent=%s execution=%d step=%d tool=%s "
        "outcome=%s progress=%s tokens_in=%d tokens_out=%d latency_ms=%d problems=%s",
        ex.run_id,
        ex.trace_id,
        ex.agent,
        ex.execution,
        step.step_number,
        step.tool,
        step.outcome,
        step.progress,
        step.tokens_in,
        step.tokens_out,
        step.latency_ms,
        problem_codes(summary_problems(step.summary)),
    )


# Ends the execution's task row and writes its one "review agent:" line (R19).
def end_execution(ex: Execution, reason: str) -> None:
    end_task(ex.run_id, ex.agent, ex.execution, reason, lease=ex.lease)
    status = "stopped"
    if reason == "completed":
        status = "completed"
    logger.info(
        "review agent: run_id=%s trace_id=%s agent=%s execution=%d status=%s "
        "stop_reason=%s steps=%d tokens_in=%d tokens_out=%d seconds=%.1f",
        ex.run_id,
        ex.trace_id,
        ex.agent,
        ex.execution,
        status,
        reason,
        ex.limits.steps_used,
        ex.tokens_in,
        ex.tokens_out,
        time.monotonic() - ex.started_real,
    )


# A skipped analyst (no ratio value in its statement) also writes its one
# "review agent:" line, so every task row has a line (R19).
def log_skipped(run_id, trace_id, agent: str, execution: int) -> None:
    logger.info(
        "review agent: run_id=%s trace_id=%s agent=%s execution=%d status=skipped "
        "stop_reason=skipped steps=0 tokens_in=0 tokens_out=0 seconds=0.0",
        run_id,
        trace_id,
        agent,
        execution,
    )


# Only the type of the error: its message could hold document text.
def log_agent_error(ex: Execution, error: Exception) -> None:
    logger.error(
        "review agent failed: run_id=%s trace_id=%s agent=%s execution=%d error=%s",
        ex.run_id,
        ex.trace_id,
        ex.agent,
        ex.execution,
        type(error).__name__,
    )


# The model gave no usable answer: the step is saved with the error's tokens.
def record_model_error(ex: Execution, step_number: int, reason: str, error, started) -> None:
    ex.tokens_in = ex.tokens_in + error.tokens_in
    ex.tokens_out = ex.tokens_out + error.tokens_out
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
    record_step(ex, step)
    ex.last_result = None


# ---------- The tool agents (R5) ----------


# The data of the agent's next step: the analyst's or the risk analyst's.
def step_data(ex: Execution, context: RunContext, needs_review: list) -> dict:
    steps_left = ex.limits.step_budget - ex.limits.steps_used
    if ex.agent in ANALYSTS:
        return build_analyst_data(context, steps_left, ex.history, ex.last_result)
    return build_risk_data(context, needs_review, steps_left, ex.history, ex.last_result)


# The gateway's check of the agent's next action. It also remembers a submit_risks that
# was refused here for its shape: the model may then send an empty list in its place, and
# that must not look like "no risks found".
def check_and_remember(ex: Execution):
    check_action = check_action_for(ex.agent)

    def check(action: ReviewAction) -> list[str]:
        problems = check_action(action)
        if action.tool == "submit_risks" and len(problems) > 0:
            ex.risks_refused = True
        return problems

    return check


# Asks the model for the next action. Returns the gateway's result, or the stop reason
# when the model could not give a usable action.
def ask_for_action(ex: Execution, context, provider, needs_review, step_number, started):
    tokens = ex.tokens_in + ex.tokens_out
    try:
        result = generate(
            AGENT_PROMPTS[ex.agent],
            step_data(ex, context, needs_review),
            review_action_model(AGENT_TOOLS[ex.agent]),
            case_id=str(context.case_id),
            trace_id=ex.trace_id,
            check=check_and_remember(ex),
            provider=provider,
            check_result=ANSWER_CHECK_FAILED,
            token_budget=ex.limits.tokens_left(tokens),
            answer_tokens=TOOL_AGENT_ANSWER_TOKENS,
        )
    except CaseBudgetExceededError as error:
        # Before ModelUnavailableError, which it is a kind of: the case used its daily
        # token budget (spec 11b), so the run names that instead of "not reached".
        record_model_error(ex, step_number, "case_budget", error, started)
        return "case_budget"
    except ModelQuotaUsedUpError as error:
        # Also before ModelUnavailableError: the provider's daily quota is used up.
        record_model_error(ex, step_number, "model_quota", error, started)
        return "model_quota"
    except ModelUnavailableError as error:
        record_model_error(ex, step_number, "model_unavailable", error, started)
        return "model_unavailable"
    except ModelOutputError as error:
        record_model_error(ex, step_number, "model_output_unusable", error, started)
        return "model_output_unusable"
    ex.tokens_in = ex.tokens_in + result.tokens_in
    ex.tokens_out = ex.tokens_out + result.tokens_out
    return result


# False when the agent could not answer a list that is sent back: its good claims would
# then be lost, which is worse than a memo without the late payments.
def has_room_for_another_step(ex: Execution, tokens_of_step: int) -> bool:
    if ex.limits.steps_used + 2 > ex.limits.most_steps:
        return False
    # The next prompt is about as long as this one; twice its tokens leaves a margin.
    return ex.limits.tokens_left(ex.tokens_in + ex.tokens_out) >= 2 * tokens_of_step


# Runs the tool, or answers a second identical call without running it (R6).
# Returns the outcome and whether the step brought new information.
def outcome_of(ex: Execution, context: RunContext, action: ReviewAction, key: str, seen: int):
    if seen == 1:
        first = ex.limits.first_step(key)
        outcome = ToolOutcome(
            result=repeated_call_result(first),
            summary={"error": "repeated_call", "first_step": first},
            outcome="repeated",
            progress_keys=[],
        )
        return outcome, False
    with Session(engine) as session:
        outcome = run_review_tool(session, context, action)
    return outcome, ex.limits.is_progress(outcome.progress_keys)


# One step of a tool agent. Returns a stop reason, or None to go on.
def one_tool_step(ex: Execution, context: RunContext, provider, needs_review) -> str | None:
    # Time, steps and tokens, in this order, before the model call (R7).
    stop = ex.limits.budget_stop(now(), ex.tokens_in + ex.tokens_out)
    if stop is not None:
        return stop

    step_number = ex.limits.steps_used + 1
    started = time.monotonic()
    result = ask_for_action(ex, context, provider, needs_review, step_number, started)
    if isinstance(result, str):
        return result

    # Before a page is open there is nothing to quote, so nothing can have been lost.
    if result.unreadable_attempts > 0 and len(context.opened_pages) > 0:
        ex.risks_refused = True

    action = result.output
    arguments = validated_review_arguments(action)

    # The same call a third time ends the agent before anything runs.
    key = RunLimits.call_key(action.tool, arguments)
    seen = ex.limits.seen_count(key)
    if seen >= REPEATS_BEFORE_STOP:
        step = StepRecord(
            step_number=step_number,
            tool=action.tool,
            arguments=arguments,
            outcome="stopped",
            progress=False,
            summary={"stop_reason": "repeated_tool_call"},
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            attempts=result.attempts,
            latency_ms=milliseconds_since(started),
        )
        record_step(ex, step, result.model, result.prompt_version)
        return "repeated_tool_call"

    if not has_room_for_another_step(ex, result.tokens_in + result.tokens_out):
        context.may_ask_for_late_payments = False
    outcome, progress = outcome_of(ex, context, action, key, seen)
    # A submit_risks that was sent back without a refusal (no page opened yet, risk lines
    # or late payments left out) is no repeated call when it comes again.
    too_early = action.tool == "submit_risks" and outcome.outcome == "tool_error"
    if not too_early:
        ex.limits.record_call(key, step_number)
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
    record_step(ex, step, result.model, result.prompt_version)
    ex.last_result = outcome.result
    if action.tool == "submit_risks" and outcome.outcome == "refused":
        ex.risks_refused = True

    # Accepted findings or risks end the agent. Its claims are the checked arguments.
    if action.tool in SUBMIT_TOOLS and outcome.outcome == "ok":
        ex.claims = arguments["claims"]
        return "completed"

    return ex.limits.progress_stop()


def tool_steps_until_stop(ex: Execution, context: RunContext, provider, needs_review) -> str:
    while True:
        # Out of budget: end before a step span opens (spec 11d R8).
        stop = ex.limits.budget_stop(now(), ex.tokens_in + ex.tokens_out)
        if stop is not None:
            return stop
        step_number = ex.limits.steps_used + 1
        with step_span(ex.run_id, step_number):
            reason = one_tool_step(ex, context, provider, needs_review)
        if reason is not None:
            return reason


# Runs one execution of a statement analyst or the risk analyst to its end.
#   agent         one of ANALYSTS or "risk_analyst"
#   context       from agent_context(): the run's case, the agent's scope and tools
#   limits        the agent's AgentLimits (AGENT_LIMITS[agent])
#   deadline      the run's deadline on this module's clock (now())
#   run_id        the run the steps belong to
#   needs_review  the ratios that need review (only the risk analyst's data shows them)
#   lease         the job's lease, passed to every write (required keyword, S4)
def run_tool_agent(
    agent: str,
    context: RunContext,
    provider: Provider,
    limits: AgentLimits,
    deadline: float,
    run_id: UUID,
    needs_review: list | None = None,
    *,
    lease: Lease | None,
) -> AgentEnd:
    if needs_review is None:
        needs_review = []
    token_budget, most_steps = budgets_left(limits, run_id, agent)
    run_limits = limits_for(limits, deadline, token_budget, most_steps)
    execution = start_task(run_id, agent, run_limits.step_budget, lease=lease)
    ex = Execution(
        run_id=run_id,
        agent=agent,
        execution=execution,
        trace_id=context.trace_id,
        limits=run_limits,
        started_real=time.monotonic(),
        lease=lease,
    )
    if agent == "risk_analyst":
        # Also a refusal of an execution that a crash interrupted (spec 08b).
        ex.risks_refused = risks_refused_before(run_id)
    try:
        reason = nothing_left_stop(run_limits)
        if reason is None:
            reason = tool_steps_until_stop(ex, context, provider, needs_review)
    except LeaseLost:
        # Another job owns the run: leave at once, write nothing more (S4).
        raise
    except ToolNotAllowed as error:
        log_agent_error(ex, error)
        reason = "error"
    except Exception as error:
        # One agent's failure must not stop the others (they run in the same superstep).
        log_agent_error(ex, error)
        reason = "error"
    end_execution(ex, reason)

    claims = []
    if reason == "completed":
        claims = ex.claims
    return AgentEnd(
        reason=reason,
        claims=claims,
        pages_read=pages_as_json(context.read_pages),
        risks_refused=ex.risks_refused,
        pages_opened=pages_as_json(context.opened_pages),
    )


# ---------- The writer (R11) ----------


def claim_count_of(draft: list) -> int:
    total = 0
    for section in draft:
        total = total + len(section["claims"])
    return total


def section_names_of(draft: list) -> list:
    names = []
    for section in draft:
        names.append(section["section"])
    return names


# When the risk analyst found no risks, Python writes "From the documents" and drops
# whatever the writer put there. Else the draft stays as it is.
def with_no_risks_section(draft: list, state: dict) -> list:
    pages = state.get("pages_without_risks", [])
    if len(pages) == 0:
        return draft
    sections = []
    for section in draft:
        if section["section"] != "document_findings":
            sections.append(section)
    sections.append(no_risks_section(pages))
    return sections


# The writer's one model call of this execution. Returns the draft, or a stop reason.
def ask_for_draft(
    ex: Execution, data: dict, context: RunContext, provider, round_number, state: dict
):
    started = time.monotonic()
    try:
        result = generate(
            AGENT_PROMPTS["writer"],
            data,
            MemoDraft,
            case_id=str(context.case_id),
            trace_id=ex.trace_id,
            check=check_draft_shape,
            provider=provider,
            check_result=ANSWER_CHECK_FAILED,
            token_budget=ex.limits.tokens_left(0),
            answer_tokens=WRITER_ANSWER_TOKENS,
            context_tokens=WRITER_CONTEXT_TOKENS,
        )
    except CaseBudgetExceededError as error:
        # Before ModelUnavailableError, which it is a kind of: the case used its daily
        # token budget (spec 11b), so the run names that instead of "not reached".
        record_model_error(ex, 1, "case_budget", error, started)
        return "case_budget"
    except ModelQuotaUsedUpError as error:
        # Also before ModelUnavailableError: the provider's daily quota is used up.
        record_model_error(ex, 1, "model_quota", error, started)
        return "model_quota"
    except ModelUnavailableError as error:
        record_model_error(ex, 1, "model_unavailable", error, started)
        return "model_unavailable"
    except ModelOutputError as error:
        record_model_error(ex, 1, "model_output_unusable", error, started)
        return "model_output_unusable"

    ex.tokens_in = ex.tokens_in + result.tokens_in
    ex.tokens_out = ex.tokens_out + result.tokens_out
    draft = []
    for section in result.output.sections:
        draft.append(section.model_dump(mode="json"))
    draft = with_no_risks_section(draft, state)
    # The full draft is in the state and in the critic's check, not in the step.
    step = StepRecord(
        step_number=1,
        tool="write_memo",
        arguments={"round": round_number, "claim_count": claim_count_of(draft)},
        outcome="ok",
        progress=True,
        summary={
            "round": round_number,
            "sections": section_names_of(draft),
            "claims": claim_count_of(draft),
        },
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        attempts=result.attempts,
        latency_ms=milliseconds_since(started),
    )
    record_step(ex, step, result.model, result.prompt_version)
    return draft


def writer_case(context: RunContext) -> dict:
    return {
        "company_name": context.company_name,
        "currency": context.currency,
        "has_loan_months": context.has_loan_months,
    }


# The overview and ratio claims the writer may copy, from the current analysis.
def claims_for_case(context: RunContext) -> dict:
    with Session(engine) as session:
        analysis = analyse_case(context.case_id, session)
    return ready_claims(analysis.ratios, context.has_loan_months)


# One execution of the writer: one draft of the whole memo. Its token budget is what
# its earlier executions left of AGENT_LIMITS["writer"] (R7).
#   state    the review's state (findings, risks, needs_review, critic_problems, rounds)
#   context  from agent_context("writer", ...): the run's case
#   lease    the job's lease, passed to every write (required keyword, S4)
# The writer's limit is counted in drafts (state["rounds"]), not in executions, so an
# interrupted execution uses up no round (M3).
def run_writer(
    state: dict,
    provider: Provider,
    deadline: float,
    run_id: UUID,
    context: RunContext,
    *,
    lease: Lease | None,
) -> AgentEnd:
    limits = AGENT_LIMITS["writer"]
    tokens_left = limits.token_budget - tokens_spent(run_id, "writer")
    run_limits = limits_for(limits, deadline, tokens_left)
    execution = start_task(run_id, "writer", run_limits.step_budget, lease=lease)
    ex = Execution(
        run_id=run_id,
        agent="writer",
        execution=execution,
        trace_id=context.trace_id,
        limits=run_limits,
        started_real=time.monotonic(),
        lease=lease,
    )
    draft = None
    try:
        reason = run_limits.budget_stop(now(), 0)
        if reason is None:
            data = build_writer_data(state, writer_case(context), claims_for_case(context))
            answer = ask_for_draft(ex, data, context, provider, data["round"], state)
            if isinstance(answer, str):
                reason = answer
            else:
                draft = answer
                reason = "completed"
    except LeaseLost:
        raise
    except Exception as error:
        log_agent_error(ex, error)
        reason = "error"
    end_execution(ex, reason)
    return AgentEnd(reason=reason, draft=draft)


# ---------- The critic (R10) ----------


# Every page any agent of this run read, with its text from the database, but only of
# documents that are still in this case (a page of a deleted document is not allowed).
def allowed_pages_for(session: Session, case_id: UUID, state: dict) -> dict:
    allowed = {}
    pages_read = state.get("pages_read", {})
    for agent in pages_read:
        for document_id, page in pages_read[agent]:
            key = (UUID(str(document_id)), page)
            if key in allowed:
                continue
            document = session.get(DocumentRow, key[0])
            if document is None or document.case_id != case_id:
                continue
            page_row = session.get(PageRow, key)
            if page_row is not None:
                allowed[key] = page_row.text
    return allowed


# What the critic checks against: the CURRENT analysis of the case and the pages read.
def critic_facts(case_id: UUID, state: dict) -> Facts:
    with Session(engine) as session:
        case = session.get(CaseRow, case_id)
        if case is None:
            raise LookupError("The case of the run does not exist.")
        analysis = analyse_case(case_id, session)
        return Facts(
            analysis=analysis,
            company_name=case.company_name,
            currency=case.currency,
            requested_amount=case.requested_amount,
            loan_months=case.loan_months,
            allowed_pages=allowed_pages_for(session, case_id, state),
        )


# The critic's stop reason for this round: passed, sent back, or the last round.
def critic_reason(problems: list, round_number: int) -> str:
    if len(problems) == 0:
        return "completed"
    if round_number < CRITIC_ROUNDS:
        return "sent_back"
    return "critic_rounds"


# One execution of the critic: checks the writer's latest draft (state["draft"]).
# Its one step: tool "check_memo", 0 tokens, the round, passed and the first problems.
#   lease  the job's lease, passed to every write (required keyword, S4)
def run_critic(
    state: dict, run_id: UUID, case_id: UUID, trace_id: str, *, lease: Lease | None
) -> AgentEnd:
    limits = AGENT_LIMITS["critic"]
    run_limits = RunLimits(
        started_seconds=now(),
        timeout_seconds=limits.seconds,
        step_budget_start=limits.step_budget_start,
        most_steps=limits.most_steps,
        token_budget=limits.token_budget,
    )
    execution = start_task(run_id, "critic", run_limits.step_budget, lease=lease)
    ex = Execution(
        run_id=run_id,
        agent="critic",
        execution=execution,
        trace_id=trace_id,
        limits=run_limits,
        started_real=time.monotonic(),
        lease=lease,
    )
    round_number = state.get("rounds", 0)
    problems = []
    try:
        started = time.monotonic()
        problems = check_memo(
            state.get("draft") or [],
            critic_facts(case_id, state),
            len(state.get("pages_without_risks", [])) > 0,
        )
        passed = len(problems) == 0
        outcome = "refused"
        if passed:
            outcome = "ok"
        shown = problems[:MOST_PROBLEMS_FOR_WRITER]
        step = StepRecord(
            step_number=1,
            tool="check_memo",
            arguments={"round": round_number},
            outcome=outcome,
            progress=passed,
            summary={"round": round_number, "passed": passed, "problems": shown},
            tokens_in=0,
            tokens_out=0,
            attempts=0,
            latency_ms=milliseconds_since(started),
        )
        record_step(ex, step)
        reason = critic_reason(problems, round_number)
    except LeaseLost:
        raise
    except Exception as error:
        log_agent_error(ex, error)
        reason = "error"
    end_execution(ex, reason)
    return AgentEnd(reason=reason, problems=problems)
