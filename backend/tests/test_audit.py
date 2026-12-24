"""The audit log of a case (spec 02b): one event per action, and the history endpoint."""

from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import audit
import rag.ask
import routes.agent_runs
import routes.documents
import routes.explanations
from ai.gateway import (
    GUARD_CHECK_FAILED,
    INVALID_OUTPUT,
    NUMBER_CHECK_FAILED,
    CaseBudgetExceededError,
    ModelOutputError,
    ModelQuotaUsedUpError,
    ModelUnavailableError,
)
from database.connection import engine
from database.tables import AuditEventRow, CaseRow, DocumentRow
from test_ask import BANK_QUESTION, ask, ask_events, indexed_case  # noqa: F401 (fixture)
from test_documents import SAMPLE, client, make_pdf, new_case, set_status, upload
from test_explanations import dubai_star_case, explain, mock  # noqa: F401 (fixture)
from test_memo_api import (  # noqa: F401 (fixture)
    approval,
    decision,
    edit_body,
    memo_case,
    memo_url,
)
from validations.audit import AuditEvent

EVENT_KEYS = {"id", "seq", "happened_at", "actor", "action", "subject_id", "detail"}


# ---------- Helpers ----------


def events_url(case_id) -> str:
    return f"/cases/{case_id}/audit-events"


# The events of a case through the API, newest first.
def events_of(case_id) -> list[dict]:
    response = client.get(events_url(case_id))
    assert response.status_code == 200, response.text
    return response.json()


def actions_of(events: list[dict]) -> list[str]:
    actions = []
    for event in events:
        actions.append(event["action"])
    return actions


# The saved rows of a case, read straight from the table (also for a deleted case).
def rows_of(case_id) -> list[AuditEventRow]:
    with Session(engine) as session:
        query = (
            select(AuditEventRow)
            .where(AuditEventRow.case_id == UUID(str(case_id)))
            .order_by(AuditEventRow.seq)
        )
        return list(session.scalars(query))


def count_all_rows() -> int:
    with Session(engine) as session:
        return len(list(session.scalars(select(AuditEventRow))))


# ---------- record_event (R2) ----------


def test_record_event_adds_one_row_without_committing():
    case_id = uuid4()
    with Session(engine) as session:
        audit.record_event(session, case_id, "case_created", subject_id=case_id)
        session.rollback()
    assert rows_of(case_id) == []


def test_record_event_refuses_an_unknown_action():
    with Session(engine) as session:
        with pytest.raises(ValueError):
            audit.record_event(session, uuid4(), "case_viewed")


def test_record_event_cuts_the_detail_to_255():
    case_id = uuid4()
    with Session(engine) as session:
        audit.record_event(session, case_id, "memo_approved", detail="x" * 300)
        session.commit()
    rows = rows_of(case_id)
    assert len(rows) == 1
    assert rows[0].detail == "x" * 255
    assert rows[0].actor == "analyst"


# ---------- Cases ----------


def test_creating_a_case_records_case_created():
    case_id = new_case()
    events = events_of(case_id)
    assert actions_of(events) == ["case_created"]
    event = events[0]
    assert event["subject_id"] == case_id
    assert event["actor"] == "analyst"
    assert event["detail"] is None


def test_a_refused_case_writes_no_event():
    before = count_all_rows()
    response = client.post("/cases", json={"company_name": ""})
    assert response.status_code == 422
    assert count_all_rows() == before


# ---------- Documents ----------


def test_an_upload_records_document_uploaded_with_its_filename():
    case_id = new_case()
    response = upload(case_id, SAMPLE, "dubai-star-trading-2025.pdf")
    assert response.status_code == 202
    events = events_of(case_id)
    assert actions_of(events) == ["document_uploaded", "case_created"]
    assert events[0]["subject_id"] == response.json()["id"]
    assert events[0]["detail"] == "dubai-star-trading-2025.pdf"


def test_a_duplicate_upload_is_409_and_writes_one_event():
    case_id = new_case()
    assert upload(case_id, SAMPLE).status_code == 202
    again = upload(case_id, SAMPLE)
    assert again.status_code == 409
    assert again.json() == {"detail": "This file is already attached to the case."}
    assert actions_of(events_of(case_id)) == ["document_uploaded", "case_created"]


def test_a_long_filename_is_logged_as_saved():
    # R7: the name is cut to 255 when saved, and the event's detail equals it.
    case_id = new_case()
    long_name = "a" * 296 + ".pdf"
    response = upload(case_id, SAMPLE, long_name)
    assert response.status_code == 202
    saved = response.json()["filename"]
    assert len(saved) == 255
    assert events_of(case_id)[0]["detail"] == saved


def test_refused_uploads_write_no_event():
    case_id = new_case()
    # 422: not a PDF.
    assert upload(case_id, b"not a pdf").status_code == 422
    # 413: too large.
    too_big = b"0" * (routes.documents.MAX_FILE_BYTES + 1)
    assert upload(case_id, too_big).status_code == 413
    assert actions_of(events_of(case_id)) == ["case_created"]


def test_an_upload_to_a_missing_case_writes_no_event():
    before = count_all_rows()
    missing = uuid4()
    assert upload(missing, SAMPLE).status_code == 404
    assert rows_of(missing) == []
    assert count_all_rows() == before


def test_a_pdf_library_error_writes_no_event(monkeypatch):
    def library_error(content):
        raise RuntimeError("code=2: out of memory")

    monkeypatch.setattr(routes.documents, "check_pdf", library_error)
    case_id = new_case()
    assert upload(case_id, SAMPLE).status_code == 503
    assert actions_of(events_of(case_id)) == ["case_created"]


# Changing the action word to one the table refuses makes the audit row fail.
def refused_audit_row(session, case_id, action, subject_id=None, detail=None):
    session.add(AuditEventRow(id=uuid4(), case_id=case_id, actor="someone", action=action))


def test_a_refused_audit_row_on_upload_is_not_shown_as_a_duplicate(monkeypatch):
    monkeypatch.setattr(routes.documents, "record_event", refused_audit_row)
    case_id = new_case()
    with pytest.raises(IntegrityError) as raised:
        upload(case_id, SAMPLE)
    assert raised.value.orig.diag.constraint_name == "ck_audit_events_actor"
    # Nothing was saved: neither the document nor an event.
    assert client.get(f"/cases/{case_id}/documents").json() == []
    assert actions_of(events_of(case_id)) == ["case_created"]


def test_a_delete_records_document_deleted_with_its_filename():
    case_id = new_case()
    document_id = upload(case_id, SAMPLE, "dubai-star-trading-2025.pdf").json()["id"]
    response = client.delete(f"/cases/{case_id}/documents/{document_id}")
    assert response.status_code == 204
    events = events_of(case_id)
    assert actions_of(events) == ["document_deleted", "document_uploaded", "case_created"]
    assert events[0]["subject_id"] == document_id
    assert events[0]["detail"] == "dubai-star-trading-2025.pdf"


def test_deleting_a_document_still_being_read_writes_one_event():
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    set_status(document_id, "processing")
    assert client.delete(f"/cases/{case_id}/documents/{document_id}").status_code == 204
    assert actions_of(events_of(case_id)).count("document_deleted") == 1


# Two deletes at the same moment: the other request removes the row after this one
# has found it. This one must answer 404 and write no second event.
def test_a_delete_that_lost_the_race_is_404_and_writes_no_event(monkeypatch):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    real_find = routes.documents.find_document

    def find_then_lose_the_race(session, case_id, document_id):
        document = real_find(session, case_id, document_id)
        with Session(engine) as other:
            other.execute(delete(DocumentRow).where(DocumentRow.id == document_id))
            other.commit()
        return document

    monkeypatch.setattr(routes.documents, "find_document", find_then_lose_the_race)
    response = client.delete(f"/cases/{case_id}/documents/{document_id}")
    assert response.status_code == 404
    assert actions_of(events_of(case_id)) == ["document_uploaded", "case_created"]


def test_a_missing_document_or_case_delete_writes_no_event():
    case_id = new_case()
    assert client.delete(f"/cases/{case_id}/documents/{uuid4()}").status_code == 404
    missing_case = uuid4()
    assert client.delete(f"/cases/{missing_case}/documents/{uuid4()}").status_code == 404
    assert actions_of(events_of(case_id)) == ["case_created"]
    assert rows_of(missing_case) == []


def test_a_document_of_another_case_writes_no_event():
    case_a = new_case("Case A LLC")
    case_b = new_case("Case B LLC")
    document_id = upload(case_a, SAMPLE).json()["id"]
    assert client.delete(f"/cases/{case_b}/documents/{document_id}").status_code == 404
    assert actions_of(events_of(case_a)) == ["document_uploaded", "case_created"]
    assert actions_of(events_of(case_b)) == ["case_created"]


# ---------- Explanations ----------


def test_an_explanation_records_the_ratio_and_its_status(mock, process_now):
    case_id = dubai_star_case(process_now)
    response = explain(case_id, "current_ratio")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    events = events_of(case_id)
    assert events[0]["action"] == "explanation_asked"
    assert events[0]["detail"] == "current_ratio: ok"
    assert events[0]["subject_id"] is None


def failing_with(error: Exception):
    def explain_ratio(*args, **kwargs):
        raise error

    return explain_ratio


# Each failure return path of the route records its status (R2); the "ok" path is above.
@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (CaseBudgetExceededError("budget"), "unavailable"),
        (ModelQuotaUsedUpError("quota"), "unavailable"),
        (ModelUnavailableError("down"), "unavailable"),
        (ModelOutputError(NUMBER_CHECK_FAILED), "withheld"),
        (ModelOutputError(GUARD_CHECK_FAILED), "withheld"),
        (ModelOutputError(INVALID_OUTPUT), "unavailable"),
    ],
)
def test_every_explanation_answer_is_recorded(
    mock, process_now, monkeypatch, error, expected_status
):
    case_id = dubai_star_case(process_now)
    monkeypatch.setattr(routes.explanations, "explain_ratio", failing_with(error))
    response = explain(case_id, "current_ratio")
    assert response.status_code == 200
    assert response.json()["status"] == expected_status
    events = events_of(case_id)
    assert actions_of(events).count("explanation_asked") == 1
    assert events[0]["detail"] == f"current_ratio: {expected_status}"


def test_a_refused_explanation_writes_no_event(mock, process_now):
    case_id = dubai_star_case(process_now)
    # 404: no such ratio.
    assert explain(case_id, "no_such_ratio").status_code == 404
    # 409: a ratio without a value (a case without documents has none).
    empty_case = new_case()
    assert explain(empty_case, "current_ratio").status_code == 409
    assert "explanation_asked" not in actions_of(events_of(case_id))
    assert actions_of(events_of(empty_case)) == ["case_created"]


# ---------- Questions (R9) ----------


def test_an_answered_question_records_its_status(indexed_case):
    case_id = indexed_case["case_id"]
    answer = ask(case_id, BANK_QUESTION)
    assert answer["status"] == "answered"
    events = events_of(case_id)
    assert events[0]["action"] == "question_asked"
    assert events[0]["detail"] == "answered"
    # Never the question itself.
    for event in events:
        assert BANK_QUESTION not in str(event)


def test_an_abstained_question_records_its_status():
    case_id = new_case()
    answer = ask(case_id, BANK_QUESTION)
    assert answer["status"] == "abstained"
    events = events_of(case_id)
    assert actions_of(events) == ["question_asked", "case_created"]
    assert events[0]["detail"] == "abstained"


def test_a_failing_write_sends_the_error_event_and_no_answer(monkeypatch):
    def broken_write(*args, **kwargs):
        raise RuntimeError("the audit write failed")

    monkeypatch.setattr(rag.ask, "record_event", broken_write)
    case_id = new_case()
    events = ask_events(case_id, BANK_QUESTION)
    names = []
    for event in events:
        names.append(event["event"])
    assert "answer" not in names
    assert names[-1] == "error"
    assert actions_of(events_of(case_id)) == ["case_created"]


def test_a_case_not_found_answer_writes_no_event(indexed_case, monkeypatch):
    def deleted(*args, **kwargs):
        raise LookupError("Case not found")

    monkeypatch.setattr(rag.ask, "search_case", deleted)
    case_id = indexed_case["case_id"]
    events = ask_events(case_id, BANK_QUESTION)
    assert events[-1]["event"] == "answer"
    assert events[-1]["data"]["reason"] == "case_not_found"
    assert "question_asked" not in actions_of(events_of(case_id))


def test_a_question_for_a_missing_case_writes_no_event():
    missing = uuid4()
    response = client.post(f"/cases/{missing}/ask", json={"question": BANK_QUESTION})
    assert response.status_code == 404
    assert rows_of(missing) == []


# ---------- Memo runs and review runs ----------


@pytest.mark.parametrize(
    ("path", "action"),
    [("agent-runs", "memo_run_started"), ("review-runs", "review_run_started")],
)
def test_starting_a_run_records_its_event(path, action):
    case_id = new_case()
    response = client.post(f"/cases/{case_id}/{path}")
    assert response.status_code == 202
    events = events_of(case_id)
    assert actions_of(events) == [action, "case_created"]
    assert events[0]["subject_id"] == response.json()["id"]


@pytest.mark.parametrize("path", ["agent-runs", "review-runs"])
def test_a_second_run_is_409_and_writes_no_event(path):
    case_id = new_case()
    assert client.post(f"/cases/{case_id}/agent-runs").status_code == 202
    assert client.post(f"/cases/{case_id}/{path}").status_code == 409
    assert actions_of(events_of(case_id)) == ["memo_run_started", "case_created"]


@pytest.mark.parametrize(
    ("path", "action"),
    [("agent-runs", "memo_run_started"), ("review-runs", "review_run_started")],
)
def test_a_run_that_could_not_be_queued_keeps_its_event(fake_queue, path, action):
    fake_queue.reachable = False
    case_id = new_case()
    response = client.post(f"/cases/{case_id}/{path}")
    fake_queue.reachable = True
    assert response.status_code == 503
    assert actions_of(events_of(case_id)) == [action, "case_created"]


@pytest.mark.parametrize("path", ["agent-runs", "review-runs"])
def test_a_run_for_a_missing_case_writes_no_event(path):
    missing = uuid4()
    assert client.post(f"/cases/{missing}/{path}").status_code == 404
    assert rows_of(missing) == []


def test_a_refused_audit_row_on_a_run_is_not_shown_as_409(monkeypatch):
    monkeypatch.setattr(routes.agent_runs, "record_event", refused_audit_row)
    case_id = new_case()
    with pytest.raises(IntegrityError) as raised:
        client.post(f"/cases/{case_id}/agent-runs")
    assert raised.value.orig.diag.constraint_name == "ck_audit_events_actor"
    assert client.get(f"/cases/{case_id}/agent-runs").json() == []


# ---------- Memos ----------


def memo_events(memo_case) -> list[dict]:
    found = []
    for event in events_of(memo_case["case_id"]):
        if event["action"].startswith("memo_"):
            found.append(event)
    return found


def test_an_edit_records_memo_edited(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.put(url, json=edit_body(memo_case["document_id"]))
    assert response.status_code == 200, response.text
    events = memo_events(memo_case)
    assert actions_of(events) == ["memo_edited"]
    assert events[0]["subject_id"] == memo_case["memo_id"]
    assert events[0]["detail"] is None


def test_a_failed_edit_writes_no_event(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    bad = edit_body(memo_case["document_id"], ratio_template="Coverage is 4.75 times.")
    assert client.put(url, json=bad).status_code == 422
    stale = edit_body(memo_case["document_id"], version=7)
    assert client.put(url, json=stale).status_code == 409
    assert memo_events(memo_case) == []


def test_an_approval_records_the_reviewer(memo_case):
    case_id = memo_case["case_id"]
    memo_id = memo_case["memo_id"]
    body = approval(case_id, memo_id)
    response = client.post(memo_url(case_id, memo_id) + "/approve", json=body)
    assert response.status_code == 200, response.text
    events = memo_events(memo_case)
    assert actions_of(events) == ["memo_approved"]
    assert events[0]["subject_id"] == memo_id
    assert events[0]["detail"] == "Layla"


def test_a_stale_approval_writes_no_event(memo_case):
    case_id = memo_case["case_id"]
    memo_id = memo_case["memo_id"]
    url = memo_url(case_id, memo_id) + "/approve"
    old_hash = decision(1, None, "0" * 64)
    assert client.post(url, json=old_hash).status_code == 409
    stale_version = decision(5, None, approval(case_id, memo_id)["rendered_hash"])
    assert client.post(url, json=stale_version).status_code == 409
    assert memo_events(memo_case) == []


def test_a_rejection_records_the_reviewer(memo_case):
    case_id = memo_case["case_id"]
    memo_id = memo_case["memo_id"]
    url = memo_url(case_id, memo_id) + "/reject"
    # 422 without a comment: no event.
    assert client.post(url, json=decision(1)).status_code == 422
    assert memo_events(memo_case) == []
    response = client.post(url, json=decision(1, "Figures need checking."))
    assert response.status_code == 200, response.text
    events = memo_events(memo_case)
    assert actions_of(events) == ["memo_rejected"]
    assert events[0]["detail"] == "Layla"
    # The comment is never in the log.
    assert "Figures need checking." not in str(events_of(case_id))


def test_a_memo_of_another_case_writes_no_event(memo_case):
    other = new_case("Other Case LLC")
    url = memo_url(other, memo_case["memo_id"]) + "/reject"
    assert client.post(url, json=decision(1, "No.")).status_code == 404
    assert actions_of(events_of(other)) == ["case_created"]
    assert memo_events(memo_case) == []


# ---------- The history endpoint (R5, R6) ----------


def test_the_history_is_newest_first_by_seq():
    case_id = new_case()
    first = upload(case_id, SAMPLE, "first.pdf").json()["id"]
    upload(case_id, make_pdf("AED\nRevenue 100"), "second.pdf")
    client.delete(f"/cases/{case_id}/documents/{first}")
    events = events_of(case_id)
    expected = ["document_deleted", "document_uploaded", "document_uploaded", "case_created"]
    assert actions_of(events) == expected
    assert events[1]["detail"] == "second.pdf"
    assert events[2]["detail"] == "first.pdf"
    for index in range(1, len(events)):
        assert events[index - 1]["seq"] > events[index]["seq"]


def test_an_event_has_exactly_the_contract_fields():
    case_id = new_case()
    event = events_of(case_id)[0]
    assert set(event) == EVENT_KEYS
    assert UUID(event["id"])
    assert isinstance(event["seq"], int)
    assert event["happened_at"]


def test_the_event_model_refuses_unknown_fields():
    with pytest.raises(ValidationError):
        AuditEvent(
            id=uuid4(),
            seq=1,
            happened_at="2026-12-24T10:00:00Z",
            actor="analyst",
            action="case_created",
            subject_id=None,
            detail=None,
            question="never",
        )


def test_another_case_never_shows_in_the_history():
    case_a = new_case("Case A LLC")
    case_b = new_case("Case B LLC")
    upload(case_a, SAMPLE)
    events_b = events_of(case_b)
    assert actions_of(events_b) == ["case_created"]
    assert events_b[0]["subject_id"] == case_b


def test_an_unknown_case_is_404():
    response = client.get(events_url(uuid4()))
    assert response.status_code == 404
    assert response.json() == {"detail": "Case not found"}


def test_limit_and_offset_page_through_the_history():
    case_id = new_case()
    upload(case_id, SAMPLE, "one.pdf")
    upload(case_id, make_pdf("AED\nRevenue 100"), "two.pdf")
    everything = events_of(case_id)
    first_page = client.get(events_url(case_id) + "?limit=2&offset=0").json()
    second_page = client.get(events_url(case_id) + "?limit=2&offset=2").json()
    assert first_page == everything[0:2]
    assert second_page == everything[2:3]


def test_the_largest_offset_is_allowed():
    case_id = new_case()
    response = client.get(events_url(case_id) + "?limit=100&offset=100000")
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=101", "offset=-1", "offset=100001", "limit=abc"],
)
def test_limits_outside_the_range_are_422(query):
    case_id = new_case()
    assert client.get(events_url(case_id) + "?" + query).status_code == 422


def test_a_request_body_is_refused():
    case_id = new_case()
    response = client.request("GET", events_url(case_id), json={"limit": 5})
    assert response.status_code == 422


def test_a_deleted_case_keeps_its_events_but_the_api_hides_them():
    case_id = new_case()
    with Session(engine) as session:
        session.delete(session.get(CaseRow, UUID(case_id)))
        session.commit()
    assert len(rows_of(case_id)) == 1
    assert client.get(events_url(case_id)).status_code == 404
