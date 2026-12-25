import logging
"""The graph of the multi-agent review (spec 08a, R3, R4, R6, R10, R18, R26).

The graph runs on seeded cases with the mock (or a wrapper around it), the real tools
and the real database. The run rows are inserted here (the job is task 5); the tests
end the run with end_review_run the way the job will."""

import inspect
import json
import os
import random
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path
from typing import TypedDict
from uuid import UUID

import pytest
from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

import agents.review_graph
import agents.review_loop
import ai.providers
from agents.review_agents import ANALYSTS, GRAPH_STEP_LIMIT
from agents.review_graph import (
    ReviewNodes,
    after_critic,
    after_gather,
    after_risk,
    after_supervisor,
    after_writer,
    build_review_graph,
    invoke_graph,
    memo_sections_of,
    merge_by_agent,
    read_saved_state,
)
from agents.review_store import Lease, end_review_run
from ai.providers import MockEmbedder, MockProvider, read_data_from_prompt
from database.connection import engine
from database.tables import MemoRow
from routes.cases import analyse_case
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_agent_loop import case_a  # noqa: F401 (fixtures)
from test_documents import new_case
from test_review_lease import LEASE_SECONDS, leased_run
from test_review_loop import (  # noqa: F401 (fixtures)
    clock,
    new_review_run,
    page_lines_of,
    run_row,
    steps_of,
    tasks_of,
    task_of,
    tools_of,
)

BACKEND = Path(__file__).parents[1]
CONFIG = {"recursion_limit": GRAPH_STEP_LIMIT, "max_concurrency": 3}


# Runs a whole review of the case: the graph, then the run's end as the job does it.
# Returns the run id and the final state.
def review(case_id, provider, nodes_class=ReviewNodes) -> tuple[UUID, dict]:
    run_id = new_review_run(case_id)
    deadline = agents.review_loop.now() + 300
    nodes = nodes_class(provider, MockEmbedder(), run_id, case_id, deadline, lease=None)
    graph = build_review_graph(nodes)
    state = invoke_graph(graph, {}, CONFIG)
    sections = None
    if state["stop_reason"] == "completed":
        sections = memo_sections_of(state)
    assert end_review_run(
        run_id, state["stop_reason"], state["stopped_agent"], sections, lease=None
    )
    return run_id, state


def memos_of(run_id) -> list:
    with Session(engine) as session:
        memos = []
        for memo in session.scalars(select(MemoRow).where(MemoRow.run_id == run_id)):
            memos.append(memo.sections)
        return memos


def executions_of(run_id, agent: str) -> list[dict]:
    found = []
    for task in tasks_of(run_id):
        if task["agent"] == agent:
            found.append(task)
    return found


# ---------- The shape of the graph (R3) ----------

EXPECTED_EDGES = {
    ("__start__", "supervisor", False),
    ("supervisor", "balance_sheet_analyst", True),
    ("supervisor", "profit_and_loss_analyst", True),
    ("supervisor", "cash_flow_analyst", True),
    ("supervisor", "__end__", True),
    ("balance_sheet_analyst", "gather", False),
    ("profit_and_loss_analyst", "gather", False),
    ("cash_flow_analyst", "gather", False),
    ("gather", "risk_analyst", True),
    ("gather", "__end__", True),
    ("risk_analyst", "writer", True),
    ("risk_analyst", "__end__", True),
    ("writer", "critic", True),
    ("writer", "__end__", True),
    ("critic", "writer", True),
    ("critic", "__end__", True),
}


def test_the_graph_has_exactly_the_sixteen_edges_of_the_spec():
    nodes = ReviewNodes(
        MockProvider(), MockEmbedder(), UUID(int=1), UUID(int=2), 0.0, "0" * 32, lease=None
    )
    graph = build_review_graph(nodes)
    edges = set()
    for edge in graph.get_graph().edges:
        edges.add((edge.source, edge.target, edge.conditional))
    assert len(EXPECTED_EDGES) == 16
    assert edges == EXPECTED_EDGES


def test_merge_by_agent_keeps_old_items_and_adds_new_ones():
    assert merge_by_agent(None, {"a": 1}) == {"a": 1}
    assert merge_by_agent({"a": 1, "b": 2}, {"b": 3, "c": 4}) == {"a": 1, "b": 3, "c": 4}
    assert merge_by_agent({"a": 1}, None) == {"a": 1}


# ---------- Each route function reaches each of its targets ----------


def test_after_supervisor_sends_the_three_analysts():
    assert after_supervisor({"stop_reason": None, "plan": ["cash_flow_analyst"]}) == ANALYSTS


def test_after_supervisor_ends_without_a_ratio_value():
    assert after_supervisor({"stop_reason": "no_ratio_value"}) == END


def test_after_gather_goes_to_the_risk_analyst():
    assert after_gather({"stop_reason": None}) == "risk_analyst"


def test_after_gather_ends_when_an_analyst_stopped():
    assert after_gather({"stop_reason": "agent_stopped"}) == END


def test_after_risk_goes_to_the_writer():
    assert after_risk({"stop_reason": None}) == "writer"


def test_after_risk_ends_without_risks():
    assert after_risk({"stop_reason": "finished_incomplete"}) == END


def test_after_writer_goes_to_the_critic():
    assert after_writer({"stop_reason": None}) == "critic"


def test_after_writer_ends_when_the_writer_stopped():
    assert after_writer({"stop_reason": "agent_stopped"}) == END


def test_after_critic_sends_the_draft_back():
    assert after_critic({"stop_reason": None}) == "writer"


def test_after_critic_ends_when_it_passed():
    assert after_critic({"stop_reason": "completed"}) == END


def test_after_critic_ends_after_the_last_round():
    assert after_critic({"stop_reason": "critic_rounds"}) == END


# ---------- The normal run (R3, R18, the worked run of case A) ----------


class RecordingNodes(ReviewNodes):
    """Writes down every node that ran."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []

    def supervisor(self, state):
        self.visited.append("supervisor")
        return super().supervisor(state)

    def analyst(self, agent, state):
        self.visited.append(agent)
        return super().analyst(agent, state)

    def gather(self, state):
        self.visited.append("gather")
        return super().gather(state)

    def risk_analyst(self, state):
        self.visited.append("risk_analyst")
        return super().risk_analyst(state)

    def writer(self, state):
        self.visited.append("writer")
        return super().writer(state)

    def critic(self, state):
        self.visited.append("critic")
        return super().critic(state)


def test_the_normal_review_of_case_a(clock, case_a):
    recorded = []

    def nodes_class(*args, **kwargs):
        nodes = RecordingNodes(*args, **kwargs)
        recorded.append(nodes)
        return nodes

    run_id, state = review(case_a["case_id"], MockProvider(), nodes_class)

    visited = recorded[0].visited
    assert sorted(visited) == sorted(
        ["supervisor", "gather", "risk_analyst", "writer", "critic"] + ANALYSTS
    )
    assert visited[0] == "supervisor"
    assert visited[4:] == ["gather", "risk_analyst", "writer", "critic"]

    assert state["stop_reason"] == "completed"
    assert state["stopped_agent"] is None
    assert state["plan"] == ANALYSTS
    assert state["rounds"] == 1
    assert "case_id" not in state
    assert "run_id" not in state

    run = run_row(run_id)
    assert run["status"] == "completed"
    assert run["steps_used"] == 14
    assert run["prompt_version"] == "memo_writer v6"
    assert run["model"] == "mock"
    steps = steps_of(run_id)
    tokens = 0
    for step in steps:
        tokens = tokens + step["tokens_in"] + step["tokens_out"]
    assert run["tokens_in"] + run["tokens_out"] == tokens

    tasks = tasks_of(run_id)
    assert len(tasks) == 6
    for task in tasks:
        assert task["execution"] == 1
        assert task["status"] == "completed"
    assert task_of(run_id, "writer")["prompt_version"] == "memo_writer v6"
    assert task_of(run_id, "critic")["prompt_version"] is None
    assert tools_of(steps_of(run_id, "critic")) == ["check_memo"]
    assert steps_of(run_id, "critic")[0]["summary"] == {"round": 1, "passed": True, "problems": []}

    memos = memos_of(run_id)
    assert len(memos) == 1
    sections = memos[0]
    names = []
    for section in sections:
        names.append(section["section"])
    assert names == ["overview", "ratios", "document_findings"]
    ratio_names = []
    for claim in sections[1]["claims"]:
        ratio_names.append(claim["citations"][0]["ratio"])
    assert ratio_names == [
        "debt_service_coverage",
        "debt_service_coverage_with_new_loan",
        "current_ratio",
        "overdue_share",
    ]

    # The analysts overlap (R6 b): the latest start is before the earliest end.
    starts = []
    ends = []
    for agent in ANALYSTS:
        task = task_of(run_id, agent)
        starts.append(task["started_at"])
        ends.append(task["finished_at"])
    assert max(starts) < min(ends)

    # No summary holds a line of a seeded page (R18).
    lines = page_lines_of(case_a["case_id"])
    for step in steps:
        summary = json.dumps(step["summary"])
        for line in lines:
            assert line not in summary
    print(
        f"normal run: steps={run['steps_used']} tokens_in={run['tokens_in']} "
        f"tokens_out={run['tokens_out']} overlap={max(starts) < min(ends)}"
    )


# ---------- The supervisor (R4) ----------


class CountingProvider(MockProvider):
    def __init__(self, mode: str = "normal"):
        super().__init__(mode)
        self.calls = 0

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        self.calls = self.calls + 1
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


def test_a_case_without_a_ratio_value_stops_at_the_supervisor(clock):
    case_id = UUID(new_case())
    provider = CountingProvider()
    run_id, state = review(case_id, provider)
    assert state["stop_reason"] == "no_ratio_value"
    assert provider.calls == 0
    assert tasks_of(run_id) == []
    assert run_row(run_id)["stop_reason"] == "no_ratio_value"
    assert memos_of(run_id) == []


def test_only_the_analysts_with_a_ratio_value_run(clock, case_a, monkeypatch, caplog):
    # A hand-built analysis: only the cash flow ratios have a value.
    def only_cash_flow(case_id, session):
        analysis = analyse_case(case_id, session)
        ratios = []
        for ratio in analysis.ratios:
            if ratio.name in ["debt_service_coverage", "debt_service_coverage_with_new_loan"]:
                ratios.append(ratio)
            else:
                ratios.append(ratio.model_copy(update={"value": None, "needs_review": None}))
        assert ratios[0].value is not None or ratios[1].value is not None
        return analysis.model_copy(update={"ratios": ratios})

    monkeypatch.setattr(agents.review_graph, "analyse_case", only_cash_flow)
    provider = CountingProvider()
    caplog.set_level(logging.INFO, logger="ai.agent")
    run_id, state = review(case_a["case_id"], provider)

    assert state["plan"] == ["cash_flow_analyst"]
    # A skipped analyst also writes its one "review agent:" line (R19).
    for agent in ["balance_sheet_analyst", "profit_and_loss_analyst"]:
        lines = []
        for record in caplog.records:
            message = record.getMessage()
            if message.startswith("review agent:") and f"agent={agent} " in message:
                lines.append(message)
        assert len(lines) == 1, lines
        assert "status=skipped stop_reason=skipped steps=0 tokens_in=0 tokens_out=0" in lines[0]
    for agent in ["balance_sheet_analyst", "profit_and_loss_analyst"]:
        task = task_of(run_id, agent)
        assert task["status"] == "skipped"
        assert task["stop_reason"] == "skipped"
        assert task["steps_used"] == 0
        assert steps_of(run_id, agent) == []
    assert task_of(run_id, "cash_flow_analyst")["status"] == "completed"


# ---------- Parallel analysts (R6) ----------


def analyst_of(prompt: str) -> str | None:
    for agent in ANALYSTS:
        if prompt.startswith(f"# {agent} v"):
            return agent
    return None


class BarrierProvider(MockProvider):
    """The first call of each analyst waits until all three have made it."""

    def __init__(self):
        super().__init__("normal")
        self.barrier = threading.Barrier(3, timeout=5)
        self.first_done = set()
        self.lock = threading.Lock()

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        agent = analyst_of(prompt)
        first = False
        with self.lock:
            if agent is not None and agent not in self.first_done:
                self.first_done.add(agent)
                first = True
        if first:
            self.barrier.wait()
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


def test_the_three_analysts_run_at_the_same_time(clock, case_a, monkeypatch):
    monkeypatch.setattr(ai.providers, "MOCK_ANALYST_SECONDS", 0)
    provider = BarrierProvider()
    run_id, state = review(case_a["case_id"], provider)
    # One after another, the barrier would break and an analyst would stop.
    assert provider.first_done == set(ANALYSTS)
    assert state["stop_reason"] == "completed"


class DelayProvider(MockProvider):
    """Each analyst's answers wait its own number of seconds; the writer's prompts are kept."""

    def __init__(self, delays: dict):
        super().__init__("normal")
        self.delays = delays
        self.writer_prompts = []

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        agent = analyst_of(prompt)
        if agent is not None:
            time.sleep(self.delays[agent])
        if prompt.startswith("# memo_writer v"):
            self.writer_prompts.append(prompt)
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


def finished_order(run_id) -> list[str]:
    ends = []
    for agent in ANALYSTS:
        ends.append((task_of(run_id, agent)["finished_at"], agent))
    ordered = []
    for finished, agent in sorted(ends):
        ordered.append(agent)
    return ordered


def test_the_findings_reach_the_writer_in_the_same_order_whatever_order_they_finish(
    clock, case_a, monkeypatch
):
    monkeypatch.setattr(ai.providers, "MOCK_ANALYST_SECONDS", 0)
    first = DelayProvider(
        {"cash_flow_analyst": 0.0, "profit_and_loss_analyst": 0.1, "balance_sheet_analyst": 0.2}
    )
    first_run, first_state = review(case_a["case_id"], first)
    second = DelayProvider(
        {"cash_flow_analyst": 0.2, "profit_and_loss_analyst": 0.1, "balance_sheet_analyst": 0.0}
    )
    second_run, second_state = review(case_a["case_id"], second)

    # Setup check: the analysts really finished in the two opposite orders.
    assert finished_order(first_run) == [
        "cash_flow_analyst",
        "profit_and_loss_analyst",
        "balance_sheet_analyst",
    ]
    assert finished_order(second_run) == [
        "balance_sheet_analyst",
        "profit_and_loss_analyst",
        "cash_flow_analyst",
    ]

    first_data = read_data_from_prompt(first.writer_prompts[0])
    second_data = read_data_from_prompt(second.writer_prompts[0])
    agents_in_data = []
    for finding in first_data["findings"]:
        agents_in_data.append(finding["agent"])
    assert agents_in_data == ANALYSTS
    assert first_data == second_data
    assert memos_of(first_run) == memos_of(second_run)


class RandomDelayProvider(MockProvider):
    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        if analyst_of(prompt) is not None:
            time.sleep(random.uniform(0, 0.03))
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


def test_the_runs_prompt_version_is_always_the_writers(clock, case_a, monkeypatch):
    monkeypatch.setattr(ai.providers, "MOCK_ANALYST_SECONDS", 0)
    for number in range(20):
        run_id, state = review(case_a["case_id"], RandomDelayProvider())
        assert state["stop_reason"] == "completed"
        assert run_row(run_id)["prompt_version"] == "memo_writer v6"


# ---------- The critic loop (R10, R11, the worked runs) ----------


def test_a_planted_number_is_sent_back_and_repaired(clock, case_a):
    normal_run, normal_state = review(case_a["case_id"], MockProvider())
    run_id, state = review(case_a["case_id"], MockProvider("plant_number"))

    # Setup check: the planted number was accepted at submit_findings.
    submitted = steps_of(run_id, "cash_flow_analyst")[2]
    assert submitted["tool"] == "submit_findings"
    assert "4.75" in json.dumps(submitted["arguments"])

    assert state["stop_reason"] == "completed"
    assert state["rounds"] == 2
    assert len(executions_of(run_id, "writer")) == 2
    critic_runs = executions_of(run_id, "critic")
    assert critic_runs[0]["status"] == "stopped"
    assert critic_runs[0]["stop_reason"] == "sent_back"
    assert critic_runs[1]["stop_reason"] == "completed"
    # Each expected problem is the start of one of the critic's problems.
    problems = steps_of(run_id, "critic")[0]["summary"]["problems"]
    expected = [
        "Ratios against sample limits: claim 1 has a digit",
        "Ratios against sample limits: claim 1 cites ratio debt_service_coverage but does not use it",
    ]
    for start in expected:
        found = False
        for problem in problems:
            if problem.startswith(start):
                found = True
        assert found, start

    run = run_row(run_id)
    assert run["steps_used"] == 16
    assert memos_of(run_id) == memos_of(normal_run)
    assert "4.75" not in json.dumps(memos_of(run_id))


def test_a_stubborn_writer_ends_critic_rounds_after_three_drafts(clock, case_a):
    run_id, state = review(case_a["case_id"], MockProvider("stubborn_writer"))
    assert state["stop_reason"] == "critic_rounds"
    writers = executions_of(run_id, "writer")
    # The fourth draft never happens.
    assert len(writers) == 3
    for task in writers:
        assert task["status"] == "completed"
    critics = executions_of(run_id, "critic")
    reasons = []
    for task in critics:
        reasons.append(task["stop_reason"])
    assert reasons == ["sent_back", "sent_back", "critic_rounds"]
    for step in steps_of(run_id, "critic"):
        assert "Overview: claim 1 states a credit decision (approved)" in step["summary"]["problems"]
    run = run_row(run_id)
    assert run["status"] == "stopped"
    assert run["stop_reason"] == "critic_rounds"
    assert memos_of(run_id) == []


def test_a_wrong_tool_stops_the_run_at_gather(clock, case_a):
    run_id, state = review(case_a["case_id"], MockProvider("wrong_tool"))
    assert state["stop_reason"] == "agent_stopped"
    assert state["stopped_agent"] == "balance_sheet_analyst"
    assert task_of(run_id, "balance_sheet_analyst")["stop_reason"] == "model_output_unusable"
    for agent in ["profit_and_loss_analyst", "cash_flow_analyst"]:
        assert task_of(run_id, agent)["status"] == "completed"
    for step in steps_of(run_id):
        assert step["tool"] != "search_documents"
    agents_seen = set()
    for task in tasks_of(run_id):
        agents_seen.add(task["agent"])
    assert agents_seen == set(ANALYSTS)
    run = run_row(run_id)
    assert run["stop_reason"] == "agent_stopped"
    assert run["stopped_agent"] == "balance_sheet_analyst"
    # A run stopped before the writer has no model or prompt version (M6).
    assert run["prompt_version"] is None
    assert memos_of(run_id) == []


# ---------- No cloud tracing (R26) ----------

TRACING_CHILD = r"""
import json
import os

import requests

urls = []


# Records the address and sends nothing.
def spy(self, method, url, *args, **kwargs):
    urls.append(str(url))
    raise requests.ConnectionError("blocked by the test")


requests.Session.request = spy

from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith.run_trees import get_cached_client
from langsmith.utils import tracing_is_enabled

import agents.review_graph

# The import set both to "false"; the test sets them back to "true".
os.environ["LANGSMITH_TRACING"] = "true"
os.environ["LANGCHAIN_TRACING_V2"] = "true"


class State(TypedDict, total=False):
    traced: bool


def node(state):
    return {"traced": tracing_is_enabled()}


builder = StateGraph(State)
builder.add_node("node", node)
builder.add_edge(START, "node")
builder.add_edge("node", END)
graph = builder.compile()


def flush():
    try:
        get_cached_client().flush()
    except Exception:
        pass


# (i) Setup check: invoked directly, the graph tries to send a trace.
direct = graph.invoke({})
flush()
direct_urls = list(urls)
urls.clear()

# (ii) Through invoke_graph: nothing is sent.
through = agents.review_graph.invoke_graph(graph, {}, {"recursion_limit": 5})
flush()
print(json.dumps({
    "direct_urls": direct_urls,
    "direct_traced": direct["traced"],
    "invoke_graph_urls": urls,
    "invoke_graph_traced": through["traced"],
}))
"""


def test_invoke_graph_sends_no_trace_even_with_langsmith_switched_on():
    environment = dict(os.environ)
    environment["LANGSMITH_TRACING"] = "true"
    environment["LANGCHAIN_TRACING_V2"] = "true"
    environment["LANGSMITH_API_KEY"] = "test-not-a-key"
    finished = subprocess.run(
        [sys.executable, "-c", TRACING_CHILD],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert finished.returncode == 0, finished.stderr[-2000:]
    result = json.loads(finished.stdout.strip().splitlines()[-1])

    # Setup check: without invoke_graph a trace really goes to LangSmith.
    smith_urls = []
    for url in result["direct_urls"]:
        if "smith.langchain.com" in url:
            smith_urls.append(url)
    assert len(smith_urls) >= 1, result
    assert result["direct_traced"] is True

    assert result["invoke_graph_urls"] == []
    assert result["invoke_graph_traced"] is False


# graph.invoke( appears in the backend only inside invoke_graph.
def test_only_invoke_graph_calls_graph_invoke():
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ["tests", ".venv"]:
            continue
        lines = path.read_text().splitlines()
        for number, line in enumerate(lines, start=1):
            if "graph.invoke(" in line:
                found.append((str(relative), number))
    assert len(found) == 1, found
    path, number = found[0]
    assert path == str(Path("agents") / "review_graph.py")

    # The line is inside the body of invoke_graph.
    lines = (BACKEND / path).read_text().splitlines()
    owner = None
    for line in lines[:number]:
        if line.startswith("def "):
            owner = line
    assert owner is not None
    assert owner.startswith("def invoke_graph(")
    assert "with langsmith.tracing_context(enabled=False):" in lines[number - 2]


def test_importing_the_graph_switches_the_langsmith_variables_off():
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"


# ---------- The graph with checkpoints (spec 08b, R6) ----------


def no_lease_nodes() -> ReviewNodes:
    return ReviewNodes(
        MockProvider(), MockEmbedder(), UUID(int=1), UUID(int=2), 0.0, "0" * 32, lease=None
    )


class TinyState(TypedDict, total=False):
    visits: int


# A one-node graph, compiled with the checkpointer given (or none).
def tiny_graph(checkpointer=None):
    def work(state: TinyState) -> dict:
        return {"visits": state.get("visits", 0) + 1}

    builder = StateGraph(TinyState)
    builder.add_node("work", work)
    builder.add_edge(START, "work")
    builder.add_edge("work", END)
    return builder.compile(checkpointer=checkpointer)


def test_build_review_graph_uses_the_checkpointer_given():
    saver = InMemorySaver()
    assert build_review_graph(no_lease_nodes(), saver).checkpointer is saver
    # Spec 08a's call without one is unchanged.
    assert build_review_graph(no_lease_nodes()).checkpointer is None


def test_invoke_graph_without_a_checkpointer_passes_no_durability_and_warns_nothing():
    graph = tiny_graph()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        state = invoke_graph(graph, {"visits": 0}, {"recursion_limit": 5})
    assert state == {"visits": 1}
    assert caught == []


def test_invoke_graph_with_a_checkpointer_passes_durability_sync():
    graph = tiny_graph(InMemorySaver())
    calls = []
    real_invoke = graph.invoke

    def spy(state, config, **options):
        calls.append(options)
        return real_invoke(state, config, **options)

    graph.invoke = spy
    config = {"configurable": {"thread_id": "t1"}, "recursion_limit": 5}
    assert invoke_graph(graph, {"visits": 0}, config) == {"visits": 1}
    assert calls == [{"durability": "sync"}]


def test_invoke_graph_with_no_state_goes_on_from_the_checkpoint():
    graph = tiny_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "t1"}, "recursion_limit": 5}
    invoke_graph(graph, {"visits": 0}, config)
    # The graph had ended: a resume runs no node and gives the final state.
    assert invoke_graph(graph, None, config) == {"visits": 1}


def test_read_saved_state_gives_the_last_checkpoint():
    graph = tiny_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "t1"}, "recursion_limit": 5}
    empty = read_saved_state(graph, config)
    assert empty.created_at is None
    assert empty.values == {}
    invoke_graph(graph, {"visits": 0}, config)
    saved = read_saved_state(graph, config)
    assert saved.values == {"visits": 1}
    assert saved.next == ()


def test_the_state_has_a_case_id_key_that_no_node_reads():
    assert "case_id" in agents.review_graph.ReviewState.__annotations__
    source = inspect.getsource(ReviewNodes)
    lines = source.splitlines()
    # Setup check: the class body was read (its nodes are in it).
    assert any("def supervisor(" in line for line in lines)
    for line in lines:
        assert '"case_id"]' not in line, line
        assert 'get("case_id"' not in line, line


def test_review_nodes_without_a_lease_is_a_type_error():
    with pytest.raises(TypeError) as raised:
        ReviewNodes(MockProvider(), MockEmbedder(), UUID(int=1), UUID(int=2), 0.0, "0" * 32)
    assert "lease" in str(raised.value)


def test_the_review_graph_has_no_delta_channel():
    graph = build_review_graph(no_lease_nodes(), InMemorySaver())
    # Setup check: the graph's channels were read.
    assert "findings" in graph.channels
    for name in graph.channels:
        assert not isinstance(graph.channels[name], DeltaChannel), name


# The nodes pass the job's lease to every loop and store call they make (S4). A call
# without it would be a TypeError, so a completed run with the spies shows each call
# got exactly this lease.
def test_the_nodes_pass_their_lease_to_every_call(clock, case_a, monkeypatch):
    seen = []

    def spy_on(module, name):
        real = getattr(module, name)

        def spy(*args, **kwargs):
            seen.append((name, kwargs["lease"]))
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, spy)

    for name in ["run_tool_agent", "run_writer", "run_critic", "skip_task"]:
        spy_on(agents.review_graph, name)
    for name in ["start_task", "end_task", "save_review_step"]:
        spy_on(agents.review_loop, name)

    run_id, token = leased_run(case_a["case_id"], seconds_left=LEASE_SECONDS)
    lease = Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)
    nodes = ReviewNodes(
        MockProvider(), MockEmbedder(), run_id, case_a["case_id"], 1300.0, lease=lease
    )
    state = invoke_graph(build_review_graph(nodes), {}, CONFIG)
    assert state["stop_reason"] == "completed"

    names = set()
    for name, given in seen:
        names.add(name)
        assert given is lease, name
    # Setup check: every kind of call was made (skip_task needs a plan without an
    # analyst; test_only_the_analysts_with_a_ratio_value_run covers that path).
    assert names == {
        "run_tool_agent",
        "run_writer",
        "run_critic",
        "start_task",
        "end_task",
        "save_review_step",
    }
    assert end_review_run(run_id, "completed", None, memo_sections_of(state), lease=lease)
