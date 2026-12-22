"""Case isolation of the multi-agent review (spec 08a, R20, hard rule 5).

Case A is Dubai Star (statement and notes). Case B is Al Noor (four files) with, on
purpose, the same Dubai Star notes PDF: another company's document, never searchable in B.
The review runs through the graph; the final state is the one the graph returns.
Every check first asserts that its setup worked (mistakes.md).

R20 (e), the runs routes with B's run id under A's case, needs task 5's routes: it is
tested in test_review_api.py."""

import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from main import app
from test_agent_loop import NOTES_FILE, add_sample, case_a  # noqa: F401 (fixtures)
from test_documents import new_case
from test_review_graph import review
from test_review_loop import clock, steps_of, tasks_of  # noqa: F401 (fixtures)

from ai.providers import MockProvider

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

    assert state["stop_reason"] == "finished_incomplete"
    agents_seen = []
    for task in tasks_of(run_id):
        agents_seen.append(task["agent"])
    assert "writer" not in agents_seen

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
