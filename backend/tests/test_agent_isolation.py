"""Case isolation of the memo agent, end to end through the API and the job (spec 07, R21).

Case A is Dubai Star (statement and notes). Case B is Al Noor (four files) with, on
purpose, the same Dubai Star notes PDF: another company's document, never searchable in B.
Every check first asserts that its setup worked (mistakes.md)."""

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import jobs.agent
from ai.providers import MockProvider
from database.connection import engine
from database.tables import MemoRow
from jobs.agent import run_agent_job
from jobs.settings import JobSettings
from main import app
from test_agent_job import set_run
from test_agent_loop import NOTES_FILE, add_sample, case_a, clock, new_run  # noqa: F401 (fixtures)
from test_documents import new_case

client = TestClient(app)

AL_NOOR_FILES = [
    "1-balance-sheet.pdf",
    "2-profit-and-loss.pdf",
    "3-cash-flow.pdf",
    "4-draft-summary.pdf",
]
RUN_NOT_FOUND = {"detail": "Agent run not found"}
MEMO_NOT_FOUND = {"detail": "Memo not found"}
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


def settings() -> JobSettings:
    return JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=120,
        processing_delay_seconds=0,
        index_timeout_seconds=600,
        agent_timeout_seconds=300,
    )


# Starts a run through the API, runs its job with the mock in this mode, and returns the
# run's detail as the API shows it.
def run_through_the_api(monkeypatch, case_id, mode: str = "normal") -> dict:
    response = client.post(f"/cases/{case_id}/agent-runs")
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]

    def mock_provider():
        return MockProvider(mode)

    monkeypatch.setattr(jobs.agent, "get_provider", mock_provider)
    asyncio.run(run_agent_job({"settings": settings()}, run_id))
    detail = client.get(f"/cases/{case_id}/agent-runs/{run_id}")
    assert detail.status_code == 200
    return detail.json()


def steps_of(run: dict, tool: str) -> list[dict]:
    found = []
    for step in run["steps"]:
        if step["tool"] == tool:
            found.append(step)
    return found


def cited_document_ids(claims: list) -> list[str]:
    ids = []
    for claim in claims:
        for citation in claim["citations"]:
            if "document_id" in citation:
                ids.append(str(citation["document_id"]))
    return ids


def accepted_sections(run: dict) -> list[str]:
    sections = []
    for step in steps_of(run, "draft_memo_section"):
        if step["summary"]["accepted"]:
            sections.append(step["summary"]["section"])
    return sections


# R21 (d): B's run never searches, reads or cites its copy of the Dubai Star notes.
def test_bs_run_never_touches_the_other_companys_document(monkeypatch, clock, case_b):  # noqa: F811
    notes_id = case_b["documents"][NOTES_FILE]
    search = client.get(f"/cases/{case_b['case_id']}/search", params={"q": "bank facilities"})
    assert search.status_code == 200
    # Setup: the notes are listed as another company's document, the four Al Noor files are not.
    listed = []
    for entry in search.json()["not_searchable"]:
        listed.append((entry["document_id"], entry["reason"]))
    assert listed == [(notes_id, "other_company")]

    run = run_through_the_api(monkeypatch, case_b["case_id"])

    # Setup check: the run searched with results, read a page, and drafted two sections.
    searches = steps_of(run, "search_documents")
    assert len(searches) >= 1
    assert len(searches[0]["summary"]["results"]) >= 1
    assert len(steps_of(run, "get_page")) >= 1
    assert sorted(accepted_sections(run)) == ["overview", "ratios"]

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "finished_incomplete"
    assert run["steps_used"] == 7
    assert run["memo_id"] is None

    for step in run["steps"]:
        summary = json.dumps(step["summary"])
        arguments = json.dumps(step["arguments"])
        assert NOTES_FILE not in summary, step
        assert notes_id not in arguments, step
        for word in DUBAI_STAR_WORDS:
            assert word not in summary, step
            assert word not in arguments, step
    for step in steps_of(run, "draft_memo_section"):
        assert notes_id not in cited_document_ids(step["arguments"]["claims"])
    assert client.get(f"/cases/{case_b['case_id']}/memos").json() == []


# R21 (a), (b) and (c): A's run sees only A; a person cannot cite B in A's memo; every
# runs and memos route with B's ids under A's case answers 404 and changes nothing.
def test_a_and_b_never_mix_through_the_api(monkeypatch, clock, case_a, case_b):  # noqa: F811
    case_a_id = case_a["case_id"]
    case_b_id = case_b["case_id"]
    a_documents = [str(case_a["trading"]), str(case_a["notes"])]

    run_a = run_through_the_api(monkeypatch, case_a_id)
    assert run_a["stop_reason"] == "completed", run_a["stop_reason"]
    memo_a = client.get(f"/cases/{case_a_id}/memos/{run_a['memo_id']}").json()

    # (a) Every page A's run read or cited is a page of A.
    for step in steps_of(run_a, "draft_memo_section"):
        for document_id in cited_document_ids(step["arguments"]["claims"]):
            assert document_id in a_documents
    for citation in memo_a["citations"]:
        if citation["kind"] == "document":
            assert citation["document_id"] in a_documents

    # (b) A person's edit of A's memo that cites a page of B is refused.
    rebuilt = edit_sections(memo_a)
    b_page = {"document_id": case_b["documents"]["1-balance-sheet.pdf"], "page": 1}
    rebuilt[2]["claims"][0]["citations"] = [b_page]
    edit = {"reviewer": "Layla", "comment": None, "version": 1, "sections": rebuilt}
    response = client.put(f"/cases/{case_a_id}/memos/{memo_a['id']}", json=edit)
    assert response.status_code == 422, response.text
    problems = response.json()["detail"]["problems"]
    assert "From the documents: claim 1 cites a page that is not in this case" in problems

    # (c) B's run and a memo of B under A's case: 404 everywhere, like an unknown id.
    run_b = new_run(case_b_id)
    set_run(run_b, status="completed", stop_reason="completed")
    with Session(engine) as session:
        memo_b = MemoRow(case_id=case_b_id, run_id=run_b, status="draft", version=1, sections=[])
        session.add(memo_b)
        session.commit()
        memo_b_id = memo_b.id

    for run_id in (run_b, uuid4()):
        response = client.get(f"/cases/{case_a_id}/agent-runs/{run_id}")
        assert (response.status_code, response.json()) == (404, RUN_NOT_FOUND)
    listed_runs = []
    for run in client.get(f"/cases/{case_a_id}/agent-runs").json():
        listed_runs.append(run["id"])
    assert str(run_b) not in listed_runs

    memo_url = f"/cases/{case_a_id}/memos/{memo_b_id}"
    decision = {"reviewer": "Layla", "comment": "No.", "version": 1}
    answers = [
        client.get(memo_url),
        client.put(memo_url, json=edit),
        client.post(f"{memo_url}/approve", json=decision),
        client.post(f"{memo_url}/reject", json=decision),
    ]
    for response in answers:
        assert (response.status_code, response.json()) == (404, MEMO_NOT_FOUND)
    listed_memos = []
    for memo in client.get(f"/cases/{case_a_id}/memos").json():
        listed_memos.append(memo["id"])
    assert str(memo_b_id) not in listed_memos
    with Session(engine) as session:
        unchanged = session.get(MemoRow, memo_b_id)
        assert unchanged.status == "draft"
        assert unchanged.version == 1
        assert unchanged.sections == []


# Rebuilds the input sections of a memo from its answer, as the web app does.
def edit_sections(memo: dict) -> list:
    by_number = {}
    for citation in memo["citations"]:
        by_number[citation["number"]] = citation
    sections = []
    for section in memo["sections"]:
        claims = []
        for claim in section["claims"]:
            citations = []
            for number in claim["citations"]:
                citation = by_number[number]
                if citation["kind"] == "document":
                    citations.append({"document_id": citation["document_id"], "page": citation["page"]})
                elif citation["kind"] == "ratio":
                    citations.append({"ratio": citation["ratio"]})
                else:
                    citations.append({"case": "loan_request"})
            claims.append({"template": claim["template"], "citations": citations})
        sections.append({"section": section["section"], "claims": claims})
    return sections


# R21 (e): the database refuses a memo that names another case's run.
def test_the_database_refuses_a_memo_with_another_cases_run():
    case_a_id = UUID(new_case("Dubai Star Trading LLC"))
    case_b_id = UUID(new_case("Al Noor Foods LLC"))
    run_b = new_run(case_b_id)
    set_run(run_b, status="completed", stop_reason="completed")
    with Session(engine) as session:
        session.add(MemoRow(case_id=case_a_id, run_id=run_b, status="draft", version=1, sections=[]))
        with pytest.raises(IntegrityError):
            session.commit()
