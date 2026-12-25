# The graph of the multi-agent review (spec 08a, R3, R4, R6, R10, R11, R26).
#
#   START -> supervisor -> (the three analysts at the same time | END)
#   [balance_sheet_analyst, profit_and_loss_analyst, cash_flow_analyst] -> gather
#   gather -> (risk_analyst | END)
#   risk_analyst -> (writer | END)
#   writer -> (critic | END)
#   critic -> (writer, when it sent the draft back | END)
#
# The supervisor, gather and the critic are plain Python. The analysts, the risk
# analyst and the writer call a model (agents/review_loop.py).
#
# The state holds plain JSON values only. The run id is NOT in it, and no node reads a
# case from it: the run and its case belong to ReviewNodes, built from the run row
# (hard rule 5). The state's one "case_id" key (spec 08b, S3) is written only by the job
# in the initial state and read only by the job's resume check. Every path to END sets
# "stop_reason".
#
# Checkpoints (spec 08b): the job compiles the graph with a GuardedSaver
# (agents/review_checkpoints.py), so LangGraph saves the state after every superstep and
# a review whose worker died goes on from its last checkpoint.
#
# LangSmith (a cloud service that LangGraph's libraries can send traces to) is never
# used (hard rule 1): invoke_graph() is the only place that runs a graph, and it runs it
# with tracing switched off.

import os
from typing import Annotated, TypedDict
from uuid import UUID

import langsmith
from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from agents.claims import SECTIONS
from agents.durations import risks_in_words
from agents.review_agents import AGENT_LIMITS, ANALYST_RATIOS, ANALYSTS
from agents.review_loop import (
    AgentEnd,
    agent_context,
    log_skipped,
    run_critic,
    run_tool_agent,
    run_writer,
)
from agents.review_store import Lease, skip_task
from ai.providers import Embedder, Provider
from calculations.ratio_rules import RATIOS
from database.connection import engine
from database.tables import AgentRunRow
from routes.cases import analyse_case
from observability import tracing

# A second defence only: tracing is switched off at every invoke (invoke_graph).
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"


# Merges the dict of one channel: old's items, then new's. Each analyst writes only its
# own key, so three analysts can write at the same time without a collision.
def merge_by_agent(old: dict | None, new: dict | None) -> dict:
    merged = {}
    if old is not None:
        for key in old:
            merged[key] = old[key]
    if new is not None:
        for key in new:
            merged[key] = new[key]
    return merged


class ReviewState(TypedDict, total=False):
    # written only by the job, read only by the job's resume check (S3); nodes take the
    # case from ReviewNodes
    case_id: str
    plan: list[str]  # analysts that run, in ANALYSTS order
    needs_review: list[str]  # ratio names, RATIOS order
    # analyst -> list of claims (ClaimIn as JSON); templates written by a model, may hold
    # copied document words
    findings: Annotated[dict, merge_by_agent]
    agent_ends: Annotated[dict, merge_by_agent]  # agent -> stop reason of its latest execution
    pages_read: Annotated[dict, merge_by_agent]  # agent -> list of [document_id, page]
    # the risk analyst's claims: templates are COPIED PAGE LINES (document text,
    # untrusted); the writer gets them only as untrusted_text
    risks: list
    # The pages the risk analyst opened, only when it looked and found nothing
    # (pages_without_risks_of below); else empty
    pages_without_risks: list
    draft: list | None  # the writer's latest draft (sections)
    critic_problems: list[str]
    rounds: int  # writer drafts so far
    stop_reason: str | None
    stopped_agent: str | None


# ---------- The route functions (conditional edges) ----------


def after_supervisor(state: ReviewState):
    if state.get("stop_reason") is not None:
        return END
    # All three analyst nodes run; an analyst not in the plan returns at once.
    return list(ANALYSTS)


def after_gather(state: ReviewState) -> str:
    if state.get("stop_reason") is not None:
        return END
    return "risk_analyst"


def after_risk(state: ReviewState) -> str:
    if state.get("stop_reason") is not None:
        return END
    return "writer"


def after_writer(state: ReviewState) -> str:
    if state.get("stop_reason") is not None:
        return END
    return "critic"


def after_critic(state: ReviewState) -> str:
    if state.get("stop_reason") is not None:
        return END
    return "writer"


# ---------- The nodes ----------


# The stop of a run that ends because one agent did not finish.
def agent_stopped(agent: str) -> dict:
    return {"stop_reason": "agent_stopped", "stopped_agent": agent}


class ReviewNodes:
    """The node functions of one run. Each node takes only the state; the run, its case
    and its deadline come from here (built from the run row)."""

    #   deadline  when the whole run must end, on agents/review_loop.py's clock (now())
    #   trace_id  the run's trace id; read from the run row when not given
    #   lease     the job's lease, passed to every write (required keyword, spec 08b S4;
    #             None only in spec 08a's direct unit tests)
    def __init__(
        self,
        provider: Provider,
        embedder: Embedder,
        run_id: UUID,
        case_id: UUID,
        deadline: float,
        trace_id: str | None = None,
        *,
        lease: Lease | None,
    ):
        self.provider = provider
        self.embedder = embedder
        self.run_id = run_id
        self.case_id = case_id
        self.deadline = deadline
        self.lease = lease
        if trace_id is None:
            trace_id = trace_id_of(run_id)
        self.trace_id = trace_id
        # Spec 11d: the job's span, kept here so every node span is its child, also the
        # three analysts that LangGraph runs in other threads.
        self.parent_context = tracing.current_context()

    # A node function wrapped in its "review.node <node>" span.
    def with_span(self, node_name: str, node_function):
        def node_with_span(state: ReviewState) -> dict:
            attributes = {"finsight.run_id": str(self.run_id), "finsight.node": node_name}
            with tracing.span("review.node " + node_name, attributes, parent=self.parent_context):
                return node_function(state)

        return node_with_span

    # ----- supervisor (R4) -----

    def supervisor(self, state: ReviewState) -> dict:
        with Session(engine) as session:
            analysis = analyse_case(self.case_id, session)
        with_value = []
        needs_review = []
        for ratio in analysis.ratios:
            if ratio.value is not None:
                with_value.append(ratio.name)
            if ratio.needs_review is True:
                needs_review.append(ratio.name)

        if len(with_value) == 0:
            return {"stop_reason": "no_ratio_value", "stopped_agent": None}

        plan = []
        for agent in ANALYSTS:
            for name in ANALYST_RATIOS[agent]:
                if name in with_value and agent not in plan:
                    plan.append(agent)
        return {
            "plan": plan,
            "needs_review": in_ratios_order(needs_review),
            "rounds": 0,
            "critic_problems": [],
            "stop_reason": None,
            "stopped_agent": None,
        }

    # ----- the three statement analysts (R5, R6) -----

    def balance_sheet_analyst(self, state: ReviewState) -> dict:
        return self.analyst("balance_sheet_analyst", state)

    def profit_and_loss_analyst(self, state: ReviewState) -> dict:
        return self.analyst("profit_and_loss_analyst", state)

    def cash_flow_analyst(self, state: ReviewState) -> dict:
        return self.analyst("cash_flow_analyst", state)

    # Writes only the analyst's own key of each channel.
    def analyst(self, agent: str, state: ReviewState) -> dict:
        if agent not in state.get("plan", []):
            execution = skip_task(self.run_id, agent, lease=self.lease)
            log_skipped(self.run_id, self.trace_id, agent, execution)
            return {
                "findings": {agent: []},
                "agent_ends": {agent: "skipped"},
                "pages_read": {agent: []},
            }
        context = agent_context(agent, self.case_id, self.trace_id, self.embedder)
        end = run_tool_agent(
            agent,
            context,
            self.provider,
            AGENT_LIMITS[agent],
            self.deadline,
            self.run_id,
            lease=self.lease,
        )
        return {
            "findings": {agent: end.claims},
            "agent_ends": {agent: end.reason},
            "pages_read": {agent: end.pages_read},
        }

    # ----- gather: waits for the three analysts -----

    # The run stops at the first analyst (ANALYSTS order) of the plan that did not
    # complete; else the risk analyst goes next.
    def gather(self, state: ReviewState) -> dict:
        ends = state.get("agent_ends", {})
        for agent in ANALYSTS:
            if agent not in state.get("plan", []):
                continue
            if ends.get(agent) != "completed":
                return agent_stopped(agent)
        return {"stop_reason": None}

    # ----- the risk analyst -----

    def risk_analyst(self, state: ReviewState) -> dict:
        agent = "risk_analyst"
        context = agent_context(agent, self.case_id, self.trace_id, self.embedder)
        end = run_tool_agent(
            agent,
            context,
            self.provider,
            AGENT_LIMITS[agent],
            self.deadline,
            self.run_id,
            state.get("needs_review", []),
            lease=self.lease,
        )
        update = {
            # "60 days" becomes "sixty days": the writer may not write a digit.
            "risks": risks_in_words(end.claims, context.read_pages),
            "agent_ends": {agent: end.reason},
            "pages_read": {agent: end.pages_read},
            "pages_without_risks": pages_without_risks_of(end),
        }
        if end.reason != "completed":
            update.update(agent_stopped(agent))
        elif len(end.claims) == 0 and len(update["pages_without_risks"]) == 0:
            # An empty list that proves nothing: the memo must not say "no risks".
            update["stop_reason"] = "finished_incomplete"
        return update

    # ----- the writer (R11) -----

    def writer(self, state: ReviewState) -> dict:
        context = agent_context("writer", self.case_id, self.trace_id, self.embedder)
        end = run_writer(
            state, self.provider, self.deadline, self.run_id, context, lease=self.lease
        )
        update = {"agent_ends": {"writer": end.reason}}
        if end.reason != "completed":
            update.update(agent_stopped("writer"))
            return update
        update["draft"] = end.draft
        update["rounds"] = state.get("rounds", 0) + 1
        return update

    # ----- the critic (R10) -----

    def critic(self, state: ReviewState) -> dict:
        end = run_critic(state, self.run_id, self.case_id, self.trace_id, lease=self.lease)
        update = {"agent_ends": {"critic": end.reason}, "critic_problems": end.problems}
        if end.reason == "completed":
            update["stop_reason"] = "completed"
        elif end.reason == "critic_rounds":
            update["stop_reason"] = "critic_rounds"
        elif end.reason != "sent_back":
            update.update(agent_stopped("critic"))
        return update


# The pages for "no risks found", or [] when the risk analyst did not show that. Its
# empty list means "I looked and found nothing" only when it finished, opened at least
# one page, and none of its risks was refused on the way (a refused risk that it then
# left out is not "no risks").
def pages_without_risks_of(end: AgentEnd) -> list:
    if end.reason != "completed" or len(end.claims) > 0:
        return []
    if end.risks_refused:
        return []
    return end.pages_opened


def trace_id_of(run_id: UUID) -> str:
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        if run is None:
            raise LookupError("The run does not exist.")
        return run.trace_id


# The ratio names in the order of RATIOS.
def in_ratios_order(names: list[str]) -> list[str]:
    ordered = []
    for rule in RATIOS:
        if rule.name in names:
            ordered.append(rule.name)
    return ordered


# ---------- The graph (R3) ----------


# Every conditional edge is added WITH the list of its targets, so get_graph() shows
# each possible edge.
#   checkpointer  the job's GuardedSaver (spec 08b), or None for a graph without
#                 checkpoints (spec 08a's tests)
def build_review_graph(nodes: ReviewNodes, checkpointer=None):
    graph = StateGraph(ReviewState)
    graph.add_node("supervisor", nodes.with_span("supervisor", nodes.supervisor))
    graph.add_node("balance_sheet_analyst", nodes.with_span("balance_sheet_analyst", nodes.balance_sheet_analyst))
    graph.add_node("profit_and_loss_analyst", nodes.with_span("profit_and_loss_analyst", nodes.profit_and_loss_analyst))
    graph.add_node("cash_flow_analyst", nodes.with_span("cash_flow_analyst", nodes.cash_flow_analyst))
    graph.add_node("gather", nodes.with_span("gather", nodes.gather))
    graph.add_node("risk_analyst", nodes.with_span("risk_analyst", nodes.risk_analyst))
    graph.add_node("writer", nodes.with_span("writer", nodes.writer))
    graph.add_node("critic", nodes.with_span("critic", nodes.critic))

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", after_supervisor, list(ANALYSTS) + [END])
    # gather waits until all three analysts are done.
    graph.add_edge(list(ANALYSTS), "gather")
    graph.add_conditional_edges("gather", after_gather, ["risk_analyst", END])
    graph.add_conditional_edges("risk_analyst", after_risk, ["writer", END])
    graph.add_conditional_edges("writer", after_writer, ["critic", END])
    graph.add_conditional_edges("critic", after_critic, ["writer", END])
    return graph.compile(checkpointer=checkpointer)


# The ONLY place in the backend that runs a graph (R26): always with LangSmith tracing
# switched off, whatever the environment says.
#   state   the initial state, or None to go on from the last checkpoint (resume)
#   config  {"recursion_limit": GRAPH_STEP_LIMIT, "max_concurrency": 3}, plus
#           {"configurable": {"thread_id": <run id>}} for a graph with checkpoints
# With a checkpointer, every save is finished before the graph goes on
# (durability "sync"). Without one, durability is not passed: LangGraph fails with it.
def invoke_graph(graph, state: dict | None, config: dict) -> dict:
    options = {}
    if graph.checkpointer is not None:
        options["durability"] = "sync"
    with langsmith.tracing_context(enabled=False):
        return graph.invoke(state, config, **options)


# The last saved state of the run's thread (spec 08b, R9 (7)): LangGraph's StateSnapshot
# (values, next, metadata, created_at, ...). Read with tracing switched off, as above.
def read_saved_state(graph, config: dict):
    with langsmith.tracing_context(enabled=False):
        return graph.get_state(config)


# The memo's sections of a finished state, in the fixed order (overview, ratios,
# document_findings). Only for a state whose stop reason is "completed": the critic
# passed the draft, so each section is in it exactly once.
def memo_sections_of(state: dict) -> list:
    draft = state.get("draft") or []
    sections = []
    for name in SECTIONS:
        for section in draft:
            if section["section"] == name:
                sections.append({"section": name, "claims": section["claims"]})
    return sections
