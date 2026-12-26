"""Case isolation of the multi-agent review (spec 08a, R20, hard rule 5).

Case A is Dubai Star (statement and notes). Case B is Al Noor (four files) with, on
purpose, the same Dubai Star notes PDF: another company's document, never searchable in B.
The review runs through the graph; the final state is the one the graph returns.
Every check first asserts that its setup worked (mistakes.md).

R20 (e), the runs routes with B's run id under A's case, needs task 5's routes: it is
tested in test_review_api.py.

Spec 08b, R16: the same with checkpoints. A run's checkpointer reads and writes only its
own thread, B's checkpoint rows never hold a Dubai Star name, and A's resume reads only
A's thread and leaves B's rows alone."""

import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import agents.review_loop
from agents.review_agents import GRAPH_STEP_LIMIT
from agents.review_checkpoints import WrongThread, open_checkpointer
from agents.review_graph import (
    ReviewNodes,
    build_review_graph,
    invoke_graph,
    memo_sections_of,
    read_saved_state,
)
from agents.review_store import Lease, end_review_run
from database.connection import engine
from main import app
from test_agent_loop import NOTES_FILE, add_sample, case_a  # noqa: F401 (fixtures)
from test_documents import new_case
from test_review_graph import CountingProvider, review
from test_review_lease import LEASE_SECONDS, leased_run
from test_review_loop import clock, steps_of, task_of, tasks_of  # noqa: F401 (fixtures)

from ai.providers import MockEmbedder, MockProvider

client = TestClient(app)

AL_NOOR_FILES = [
    "1-balance-sheet.pdf",
    "2-profit-and-loss.pdf",
    "3-cash-flow.pdf",
    "4-draft-summary.pdf",
]
# Names from the Dubai Star notes, which must never reach B's run.
DUBAI_STAR_WORDS = ["Gulf Crescent", "Star Logistics"]


@pytest.fixture
def case_b(process_now, index_now):
    case_id = new_case("Al Noor Foods LLC")
    documents = {}
    for filename in AL_NOOR_FILES:
        documents[filename] = add_sample(process_now, index_now, case_id, filename)
    documents[NOTES_FILE] = add_sample(process_now, index_now, case_id, NOTES_FILE)
    return {"case_id": UUID(case_id), "documents": documents}


def cited_document_ids(claims: list) -> list[str]:
    ids = []
    for claim in claims:
        for citation in claim["citations"]:
            if "document_id" in citation:
                ids.append(str(citation["document_id"]))
    return ids


# R20 (d): B's review never searches, reads or cites its copy of the Dubai Star notes.
def test_bs_review_never_touches_the_other_companys_document(clock, case_b):  # noqa: F811
    notes_id = case_b["documents"][NOTES_FILE]
    search = client.get(f"/cases/{case_b['case_id']}/search", params={"q": "bank facilities"})
    assert search.status_code == 200
    # Setup: the notes are listed as another company's document, the four Al Noor files
    # are searchable.
    listed = []
    for entry in search.json()["not_searchable"]:
        listed.append((entry["document_id"], entry["reason"]))
    assert listed == [(notes_id, "other_company")]

    run_id, state = review(case_b["case_id"], MockProvider())

    # Setup check: the risk analyst searched with a result and read a page, and at least
    # one analyst completed.
    risk_steps = steps_of(run_id, "risk_analyst")
    assert risk_steps[0]["tool"] == "search_documents"
    assert len(risk_steps[0]["summary"]["results"]) >= 1
    assert risk_steps[1]["tool"] == "get_page"
    completed = []
    for task in tasks_of(run_id):
        if task["status"] == "completed":
            completed.append(task["agent"])
    assert len(completed) >= 1

    # The page it opened has no risk line, but B's cash flow statement has overdue
    # receivables: the empty list was sent back, and the memo names them, citing only B's
    # own page. The guarantee in the other company's notes is never shown.
    lines_shown = risk_steps[2]
    assert lines_shown["outcome"] == "tool_error"
    assert lines_shown["summary"]["lines"] == 1
    assert state["stop_reason"] == "completed"
    findings = memo_sections_of(state)[2]["claims"]
    assert len(findings) == 1
    assert findings[0]["template"] == "More than sixty days past due"
    cited = cited_document_ids(findings)
    assert len(cited) == 1
    assert cited[0] == case_b["documents"]["3-cash-flow.pdf"]
    assert cited[0] != notes_id

    for step in steps_of(run_id):
        summary = json.dumps(step["summary"])
        arguments = json.dumps(step["arguments"])
        assert NOTES_FILE not in summary, step
        assert notes_id not in arguments, step
        for word in DUBAI_STAR_WORDS:
            assert word not in summary, step
            assert word not in arguments, step
        if step["tool"] in ["submit_findings", "submit_risks"]:
            assert notes_id not in cited_document_ids(step["arguments"]["claims"])

    # The final state names neither the document nor its company's words.
    final = json.dumps(state)
    assert notes_id not in final
    for word in DUBAI_STAR_WORDS:
        assert word not in final


# R20 (a), (b), (c): A's review sees only A's documents; the state holds no case id.
def test_as_review_reads_and_cites_only_as_pages(clock, case_a, case_b):  # noqa: F811
    a_documents = [str(case_a["trading"]), str(case_a["notes"])]
    run_id, state = review(case_a["case_id"], MockProvider())
    assert state["stop_reason"] == "completed"

    # Setup check: pages were read.
    pages = []
    for agent in state["pages_read"]:
        for document_id, page in state["pages_read"][agent]:
            pages.append(document_id)
    assert len(pages) >= 1
    for document_id in pages:
        assert document_id in a_documents

    for section in state["draft"]:
        for document_id in cited_document_ids(section["claims"]):
            assert document_id in a_documents

    final = json.dumps(state)
    assert str(case_a["case_id"]) not in final
    assert str(run_id) not in final
    for document_id in case_b["documents"].values():
        assert document_id not in final


# ---------- Checkpoints (spec 08b, R16) ----------


class Killed(BaseException):
    """Stands for a killed worker: not caught by "except Exception"."""


# A running review run of the case with a lease, as the job leaves it after
# mark_review_running.
def leased_review(case_id) -> Lease:
    run_id, token = leased_run(case_id, seconds_left=LEASE_SECONDS)
    return Lease(run_id=run_id, token=token, seconds=LEASE_SECONDS)


# The job's config (jobs/review.py's graph_config, task 5): the thread is the run id.
def thread_config(run_id) -> dict:
    return {
        "configurable": {"thread_id": str(run_id)},
        "recursion_limit": GRAPH_STEP_LIMIT,
        "max_concurrency": 3,
    }


# Runs the review graph of the run with the guarded checkpointer, as the job does.
#   state  the initial state, or None to go on from the last checkpoint
def run_with_checkpoints(lease: Lease, case_id, provider, state):
    with open_checkpointer(lease) as saver:
        deadline = agents.review_loop.now() + 300
        nodes = ReviewNodes(
            provider, MockEmbedder(), lease.run_id, case_id, deadline, lease=lease
        )
        graph = build_review_graph(nodes, saver)
        return invoke_graph(graph, state, thread_config(lease.run_id))


def first_state(case_id) -> dict:
    return {"case_id": str(case_id)}


# Every checkpoint row of the run's thread, as bytes: JSONB as text, blobs as bytes.
# Returns the rows and the number of blob rows (checkpoint_blobs).
def checkpoint_rows(run_id) -> tuple[list[bytes], int]:
    thread = {"thread": str(run_id)}
    rows = []
    blob_rows = 0
    with Session(engine) as session:
        statement = text(
            "SELECT checkpoint::text AS c, metadata::text AS m FROM checkpoints "
            "WHERE thread_id = :thread ORDER BY checkpoint_id"
        )
        for row in session.execute(statement, thread):
            rows.append(row.c.encode())
            rows.append(row.m.encode())
        statement = text(
            "SELECT blob FROM checkpoint_blobs WHERE thread_id = :thread "
            "ORDER BY channel, version"
        )
        for row in session.execute(statement, thread):
            blob_rows = blob_rows + 1
            if row.blob is not None:
                rows.append(bytes(row.blob))
        statement = text(
            "SELECT blob FROM checkpoint_writes WHERE thread_id = :thread "
            "ORDER BY checkpoint_id, task_id, idx"
        )
        for row in session.execute(statement, thread):
            if row.blob is not None:
                rows.append(bytes(row.blob))
    return rows, blob_rows


class CheckpointReadingProvider(MockProvider):
    """The mock; before each model call it reads every checkpoint row of the run and
    records whether a Dubai Star name occurs in any of them."""

    def __init__(self):
        super().__init__("normal")
        self.run_id = None
        self.reads = []  # (blob rows, names found)

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        rows, blob_rows = checkpoint_rows(self.run_id)
        found = []
        for row in rows:
            for word in DUBAI_STAR_WORDS:
                if word.encode() in row and word not in found:
                    found.append(word)
        self.reads.append((blob_rows, found))
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


# R16 (c): while B's review runs, no checkpoint row of B's thread holds a Dubai Star name.
def test_bs_checkpoints_never_hold_the_other_companys_names(clock, case_b):  # noqa: F811
    lease = leased_review(case_b["case_id"])
    provider = CheckpointReadingProvider()
    provider.run_id = lease.run_id
    state = run_with_checkpoints(lease, case_b["case_id"], provider, first_state(case_b["case_id"]))
    assert state["stop_reason"] == "completed"

    # Setup check: at least 3 reads saw at least one blob row.
    reads_with_blobs = 0
    for blob_rows, found in provider.reads:
        if blob_rows >= 1:
            reads_with_blobs = reads_with_blobs + 1
    assert reads_with_blobs >= 3, provider.reads

    for blob_rows, found in provider.reads:
        assert found == [], provider.reads
    rows, blob_rows = checkpoint_rows(lease.run_id)
    for row in rows:
        for word in DUBAI_STAR_WORDS:
            assert word.encode() not in row

    # R16 (e): ending the run removes its checkpoints.
    assert end_review_run(
        lease.run_id, state["stop_reason"], None, memo_sections_of(state), lease=lease
    )
    assert checkpoint_rows(lease.run_id) == ([], 0)


# R16 (a): a run's checkpointer refuses another run's thread before any node runs.
def test_a_runs_checkpointer_refuses_another_runs_thread(clock, case_a, case_b):  # noqa: F811
    lease_a = leased_review(case_a["case_id"])
    lease_b = leased_review(case_b["case_id"])
    provider = CountingProvider()
    with open_checkpointer(lease_a) as saver:
        nodes = ReviewNodes(
            provider, MockEmbedder(), lease_a.run_id, case_a["case_id"], 1300.0, lease=lease_a
        )
        graph = build_review_graph(nodes, saver)
        with pytest.raises(WrongThread):
            invoke_graph(graph, first_state(case_a["case_id"]), thread_config(lease_b.run_id))
    assert provider.calls == 0
    assert tasks_of(lease_a.run_id) == []
    assert tasks_of(lease_b.run_id) == []
    assert checkpoint_rows(lease_a.run_id) == ([], 0)
    assert checkpoint_rows(lease_b.run_id) == ([], 0)


class KillingProvider(MockProvider):
    """The mock, but the worker "dies" at the risk analyst's first model call."""

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        if prompt.startswith("# risk_analyst v"):
            raise Killed()
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


# Every checkpoint row of the thread with its content, to compare before and after.
def thread_contents(run_id) -> list:
    rows, blob_rows = checkpoint_rows(run_id)
    return sorted(rows)


# R16 (d): with checkpoints of A and of B in the tables, A's resume reads only A's
# thread and leaves B's rows unchanged in number and content.
def test_as_resume_reads_only_as_thread(clock, case_a, case_b):  # noqa: F811
    lease_b = leased_review(case_b["case_id"])
    state_b = run_with_checkpoints(
        lease_b, case_b["case_id"], MockProvider(), first_state(case_b["case_id"])
    )
    assert state_b["stop_reason"] == "completed"
    b_before = thread_contents(lease_b.run_id)
    # Setup check: B has checkpoint rows (its run is not ended, so they stay).
    assert len(b_before) >= 3

    lease_a = leased_review(case_a["case_id"])
    with pytest.raises(Killed):
        run_with_checkpoints(
            lease_a, case_a["case_id"], KillingProvider(), first_state(case_a["case_id"])
        )
    # Setup check: A was killed during the risk analyst, after the analysts were saved.
    assert task_of(lease_a.run_id, "risk_analyst")["status"] == "running"
    assert len(thread_contents(lease_a.run_id)) >= 3

    # The resume, as a new job: a new connection, the run's lease.
    provider = CountingProvider()
    with open_checkpointer(lease_a) as saver:
        nodes = ReviewNodes(
            provider, MockEmbedder(), lease_a.run_id, case_a["case_id"], 1300.0, lease=lease_a
        )
        graph = build_review_graph(nodes, saver)
        config = thread_config(lease_a.run_id)
        saved = read_saved_state(graph, config)
        assert saved.values["case_id"] == str(case_a["case_id"])
        assert saved.next == ("risk_analyst",)
        state_a = invoke_graph(graph, None, config)

    assert state_a["stop_reason"] == "completed"
    assert state_a["case_id"] == str(case_a["case_id"])
    # Only the risk analyst (4), the writer (1) ran again: no analyst was repeated.
    assert provider.calls == 5
    assert task_of(lease_a.run_id, "risk_analyst", 2)["status"] == "completed"
    assert thread_contents(lease_b.run_id) == b_before

    sections = memo_sections_of(state_a)
    assert end_review_run(lease_a.run_id, "completed", None, sections, lease=lease_a)
    assert checkpoint_rows(lease_a.run_id) == ([], 0)
    assert thread_contents(lease_b.run_id) == b_before
    assert end_review_run(lease_b.run_id, "finished_incomplete", None, None, lease=lease_b)
