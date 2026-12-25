"""The memo API: read, edit, approve and reject a credit memo (spec 07, R16)."""

import json
import threading
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agents.claims import NO_RISKS_TEMPLATE, no_risks_section
from database.connection import engine
from database.tables import CaseRow, MemoApprovalRow, MemoRow
from main import app
from test_agent_job import set_run
from test_agent_loop import NOTES_FILE, SAMPLES, TRADING_FILE, new_run
from test_ask import add_document
from test_documents import new_case, upload

client = TestClient(app)

MEMO_NOT_FOUND = {"detail": "Memo not found"}
CASE_NOT_FOUND = {"detail": "Case not found"}
FINAL_APPROVED = {"detail": "This memo is final (approved)."}
FINAL_REJECTED = {"detail": "This memo is final (rejected)."}
CHANGED = {"detail": "The memo was changed by someone else. Reload it."}
CHECKS_FAILED = "The memo did not pass the checks."

OVERVIEW_TEMPLATE = (
    "{case:company_name} asks for a loan of {case:requested_amount} over {case:loan_months}."
)
RATIO_TEMPLATE = (
    "Debt service coverage is {ratio:debt_service_coverage}; the sample limit is "
    "{limit:debt_service_coverage}, so the result is: {result:debt_service_coverage}."
)
RATIO_TEXT = (
    "Debt service coverage is 1.89 times; the sample limit is at least 1.25 times, "
    "so the result is: within the limit."
)
FINDING_TEMPLATE = "The statement shows the financial position of the company."


def memo_sections(document_id) -> list:
    return [
        {
            "section": "overview",
            "claims": [{"template": OVERVIEW_TEMPLATE, "citations": [{"case": "loan_request"}]}],
        },
        {
            "section": "ratios",
            "claims": [
                {"template": RATIO_TEMPLATE, "citations": [{"ratio": "debt_service_coverage"}]}
            ],
        },
        {
            "section": "document_findings",
            "claims": [
                {
                    "template": FINDING_TEMPLATE,
                    "citations": [{"document_id": str(document_id), "page": 1}],
                }
            ],
        },
    ]


# A draft memo of a completed run of the case, as the loop would create it.
def new_memo(case_id, document_id) -> UUID:
    run_id = new_run(case_id)
    set_run(run_id, status="completed", stop_reason="completed")
    with Session(engine) as session:
        memo = MemoRow(
            case_id=case_id,
            run_id=run_id,
            status="draft",
            version=1,
            sections=memo_sections(document_id),
        )
        session.add(memo)
        session.commit()
        return memo.id


# A Dubai Star case with the trading statement read and indexed, and one draft memo.
@pytest.fixture
def memo_case(process_now, index_now):
    case_id = new_case("Dubai Star Trading LLC")
    content = (SAMPLES / TRADING_FILE).read_bytes()
    document_id = add_document(process_now, index_now, case_id, content, TRADING_FILE)
    memo_id = new_memo(UUID(case_id), UUID(document_id))
    return {"case_id": case_id, "document_id": document_id, "memo_id": str(memo_id)}


def memo_url(case_id, memo_id) -> str:
    return f"/cases/{case_id}/memos/{memo_id}"


def get_memo(case_id, memo_id) -> dict:
    response = client.get(memo_url(case_id, memo_id))
    assert response.status_code == 200, response.text
    return response.json()


def memo_row(memo_id) -> MemoRow:
    with Session(engine) as session:
        return session.get(MemoRow, memo_id)


def approval_rows(memo_id) -> list[MemoApprovalRow]:
    with Session(engine) as session:
        query = (
            select(MemoApprovalRow)
            .where(MemoApprovalRow.memo_id == memo_id)
            .order_by(MemoApprovalRow.created_at)
        )
        return list(session.scalars(query))


def edit_body(document_id, version: int = 1, ratio_template: str = RATIO_TEMPLATE) -> dict:
    sections = memo_sections(document_id)
    sections[1]["claims"][0]["template"] = ratio_template
    return {"reviewer": "Layla", "comment": None, "version": version, "sections": sections}


def decision(version: int = 1, comment: str | None = None, rendered_hash: str | None = None) -> dict:
    body = {"reviewer": "Layla", "comment": comment, "version": version}
    if rendered_hash is not None:
        body["rendered_hash"] = rendered_hash
    return body


# The body of an approval: the version and the rendered_hash of the memo as it reads now,
# as the web app sends them (changed after the PR 9 review, 2026-12-22, R4).
def approval(case_id, memo_id, comment: str | None = None) -> dict:
    memo = get_memo(case_id, memo_id)
    return decision(memo["version"], comment, memo["rendered_hash"])


# ---------- Reading ----------


def test_the_detail_renders_every_claim_with_the_engine(memo_case):
    memo = get_memo(memo_case["case_id"], memo_case["memo_id"])
    assert memo["status"] == "draft"
    assert memo["version"] == 1
    titles = []
    for section in memo["sections"]:
        titles.append(section["title"])
    assert titles == ["Overview", "Ratios against sample limits", "From the documents"]
    overview = memo["sections"][0]["claims"][0]
    assert overview["template"] == OVERVIEW_TEMPLATE
    assert overview["text"] == (
        "Dubai Star Trading LLC asks for a loan of AED 250,000.00 over 36 months."
    )
    assert overview["citations"] == [1]
    ratio = memo["sections"][1]["claims"][0]
    assert ratio["text"] == RATIO_TEXT
    assert ratio["citations"] == [2]
    assert memo["sections"][2]["claims"][0]["citations"] == [3]

    labels = []
    for citation in memo["citations"]:
        labels.append((citation["number"], citation["kind"], citation["label"]))
    assert labels == [
        (1, "case", "Case: loan request"),
        (2, "ratio", "Ratio: debt service coverage"),
        (3, "document", f"{TRADING_FILE}, page 1"),
    ]
    assert memo["problems"] == []
    assert memo["can_approve"] is True
    assert memo["notes"] == []
    assert memo["decided_by"] is None
    assert memo["decision_comment"] is None
    assert memo["decided_at"] is None
    assert memo["history"] == []


def test_the_list_shows_the_memos_of_the_case_newest_first(memo_case):
    case_id = memo_case["case_id"]
    second = new_memo(UUID(case_id), UUID(memo_case["document_id"]))
    with Session(engine) as session:
        # Make the order certain: the first memo is one hour older.
        first_row = session.get(MemoRow, UUID(memo_case["memo_id"]))
        second_row = session.get(MemoRow, second)
        first_row.created_at = second_row.created_at.replace(year=2025)
        session.commit()

    response = client.get(f"/cases/{case_id}/memos")
    assert response.status_code == 200
    ids = []
    for memo in response.json():
        ids.append(memo["id"])
        assert memo["history"] == []
    assert ids == [str(second), memo_case["memo_id"]]


def test_the_list_of_an_unknown_case_is_404():
    response = client.get(f"/cases/{uuid4()}/memos")
    assert (response.status_code, response.json()) == (404, CASE_NOT_FOUND)


def test_notes_name_documents_still_being_read(memo_case):
    # Uploaded but never processed: it stays "queued". (Another file: the same file twice is 409.)
    content = (SAMPLES / NOTES_FILE).read_bytes()
    assert upload(memo_case["case_id"], content, NOTES_FILE).status_code == 202
    memo = get_memo(memo_case["case_id"], memo_case["memo_id"])
    assert memo["notes"] == ["1 document is still being read; its figures are not included yet."]


def test_a_memo_of_another_case_is_404_everywhere_and_unchanged(memo_case):
    other_case = new_case("Al Noor Foods LLC")
    case_id = memo_case["case_id"]
    memo_id = memo_case["memo_id"]
    document_id = memo_case["document_id"]
    url = memo_url(other_case, memo_id)
    unknown = memo_url(case_id, uuid4())

    for target in (url, unknown):
        answers = [
            client.get(target),
            client.put(target, json=edit_body(document_id)),
            client.post(f"{target}/approve", json=decision()),
            client.post(f"{target}/reject", json=decision(comment="No.")),
        ]
        for response in answers:
            assert (response.status_code, response.json()) == (404, MEMO_NOT_FOUND), target

    row = memo_row(UUID(memo_id))
    assert row.status == "draft"
    assert row.version == 1
    assert approval_rows(UUID(memo_id)) == []


# ---------- Edit ----------


def test_an_edit_with_a_digit_is_refused_and_not_saved(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    body = edit_body(memo_case["document_id"], ratio_template="Debt service coverage is 1.9 times.")
    response = client.put(url, json=body)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["message"] == CHECKS_FAILED
    assert detail["problems"][0].startswith("Ratios against sample limits: claim 1 has a digit")
    row = memo_row(UUID(memo_case["memo_id"]))
    assert row.version == 1
    assert row.sections == memo_sections(memo_case["document_id"])
    assert approval_rows(row.id) == []


def test_a_valid_edit_saves_version_2_with_the_old_sections(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    template = "Debt service coverage is {ratio:debt_service_coverage}."
    body = edit_body(memo_case["document_id"], ratio_template=template)
    body["comment"] = "Shorter."
    response = client.put(url, json=body)
    assert response.status_code == 200, response.text
    memo = response.json()
    assert memo["version"] == 2
    assert memo["status"] == "draft"
    assert memo["sections"][1]["claims"][0]["text"] == "Debt service coverage is 1.89 times."
    # An edit never fills the decision fields.
    assert memo["decided_by"] is None
    assert memo["decision_comment"] is None
    assert len(memo["history"]) == 1
    assert memo["history"][0]["action"] == "edited"
    assert memo["history"][0]["memo_version"] == 2

    rows = approval_rows(UUID(memo_case["memo_id"]))
    assert len(rows) == 1
    assert rows[0].action == "edited"
    assert rows[0].reviewer == "Layla"
    assert rows[0].comment == "Shorter."
    assert rows[0].sections_before == memo_sections(memo_case["document_id"])


def test_a_stale_version_is_409(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    assert client.put(url, json=edit_body(memo_case["document_id"])).status_code == 200
    response = client.put(url, json=edit_body(memo_case["document_id"], version=1))
    assert (response.status_code, response.json()) == (409, CHANGED)
    response = client.post(f"{url}/approve", json=decision(version=1))
    assert (response.status_code, response.json()) == (409, CHANGED)
    response = client.post(f"{url}/reject", json=decision(version=1, comment="No."))
    assert (response.status_code, response.json()) == (409, CHANGED)


@pytest.mark.parametrize("change", ["missing", "twice"])
def test_an_edit_must_name_each_section_once(memo_case, change):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    body = edit_body(memo_case["document_id"])
    if change == "missing":
        body["sections"] = body["sections"][:2]
    else:
        body["sections"][2] = body["sections"][1]
    response = client.put(url, json=body)
    assert response.status_code == 422, response.text
    assert memo_row(UUID(memo_case["memo_id"])).version == 1


def test_an_edit_may_cite_any_page_of_the_case_but_not_another_case(memo_case, process_now, index_now):
    other_case = new_case("Dubai Star Trading LLC")
    content = (SAMPLES / TRADING_FILE).read_bytes()
    other_document = add_document(process_now, index_now, other_case, content, TRADING_FILE)
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])

    body = edit_body(memo_case["document_id"])
    body["sections"][2]["claims"][0]["citations"] = [{"document_id": other_document, "page": 1}]
    response = client.put(url, json=body)
    assert response.status_code == 422
    problems = response.json()["detail"]["problems"]
    assert problems == ["From the documents: claim 1 cites a page that is not in this case"]


# ---------- Approve and reject ----------


def test_approval_freezes_the_text(memo_case):
    case_id = memo_case["case_id"]
    approved_id = memo_case["memo_id"]
    draft_id = str(new_memo(UUID(case_id), UUID(memo_case["document_id"])))

    response = client.post(
        f"{memo_url(case_id, approved_id)}/approve", json=approval(case_id, approved_id)
    )
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["status"] == "approved"
    assert approved["decided_by"] == "Layla"
    assert approved["decided_at"] is not None
    assert approved["can_approve"] is False
    assert approved["problems"] == []
    assert approved["sections"][1]["claims"][0]["text"] == RATIO_TEXT
    actions = []
    for action in approved["history"]:
        actions.append(action["action"])
    assert actions == ["approved"]

    # The statement is deleted: the ratio loses its value and the page is gone.
    deleted = client.delete(f"/cases/{case_id}/documents/{memo_case['document_id']}")
    assert deleted.status_code == 204

    after = get_memo(case_id, approved_id)
    assert after["sections"] == approved["sections"]
    assert after["citations"] == approved["citations"]
    assert after["notes"] == approved["notes"]
    assert after["problems"] == []

    # The draft is rendered with the current analysis: now it has problems.
    draft = get_memo(case_id, draft_id)
    assert draft["can_approve"] is False
    assert (
        "Ratios against sample limits: claim 1 uses ratio debt_service_coverage, which has no value"
        in draft["problems"]
    )
    assert "From the documents: claim 1 cites a page that is not in this case" in draft["problems"]

    response = client.post(f"{memo_url(case_id, draft_id)}/approve", json=approval(case_id, draft_id))
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["message"] == CHECKS_FAILED
    assert detail["problems"] == draft["problems"]
    assert memo_row(UUID(draft_id)).status == "draft"


def test_a_final_memo_never_changes(memo_case, process_now, index_now):
    case_id = memo_case["case_id"]
    document_id = memo_case["document_id"]
    approved_id = memo_case["memo_id"]
    rejected_id = str(new_memo(UUID(case_id), UUID(document_id)))
    body = approval(case_id, approved_id)
    assert client.post(f"{memo_url(case_id, approved_id)}/approve", json=body).status_code == 200
    response = client.post(f"{memo_url(case_id, rejected_id)}/reject", json=decision(comment="No."))
    assert response.status_code == 200

    for memo_id, final in ((approved_id, FINAL_APPROVED), (rejected_id, FINAL_REJECTED)):
        url = memo_url(case_id, memo_id)
        answers = [
            client.put(url, json=edit_body(document_id)),
            client.post(f"{url}/approve", json=decision()),
            client.post(f"{url}/reject", json=decision(comment="Again.")),
        ]
        for response in answers:
            assert (response.status_code, response.json()) == (409, final)


@pytest.mark.parametrize("comment", [None, "", "   "])
def test_reject_needs_a_comment(memo_case, comment):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.post(f"{url}/reject", json=decision(comment=comment))
    assert response.status_code == 422, response.text
    assert memo_row(UUID(memo_case["memo_id"])).status == "draft"


def test_reject_records_the_reviewer_and_comment(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.post(f"{url}/reject", json=decision(comment="Figures too old."))
    assert response.status_code == 200, response.text
    memo = response.json()
    assert memo["status"] == "rejected"
    assert memo["decided_by"] == "Layla"
    assert memo["decision_comment"] == "Figures too old."
    assert memo["decided_at"] is not None
    assert memo["can_approve"] is False
    assert memo["history"][0]["action"] == "rejected"
    assert memo["history"][0]["memo_version"] == 1


def test_two_approvals_at_once_give_one_200_and_one_409(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    body = approval(memo_case["case_id"], memo_case["memo_id"])
    barrier = threading.Barrier(2)
    codes = []

    def approve():
        own_client = TestClient(app)
        barrier.wait()
        codes.append(own_client.post(f"{url}/approve", json=body).status_code)

    threads = [threading.Thread(target=approve), threading.Thread(target=approve)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(codes) == [200, 409]
    assert len(approval_rows(UUID(memo_case["memo_id"]))) == 1


# ---------- Changed after the PR 9 review (2026-12-22) ----------


def remove_loan_months(case_id) -> None:
    with Session(engine) as session:
        session.execute(update(CaseRow).where(CaseRow.id == case_id).values(loan_months=None))
        session.commit()


# R1: a case made before the loan term existed (loan_months NULL) never shows "0 months";
# the claim that uses the term is named as a problem instead.
def test_a_case_without_a_term_shows_a_problem_not_zero_months(memo_case):
    remove_loan_months(UUID(memo_case["case_id"]))
    memo = get_memo(memo_case["case_id"], memo_case["memo_id"])
    text = memo["sections"][0]["claims"][0]["text"]
    assert "0 months" not in text
    assert text.endswith("over {case:loan_months}.")
    assert "Overview: claim 1 uses case loan_months, which has no value" in memo["problems"]
    assert memo["can_approve"] is False


UNSTORABLE = ["a\x00b", "a\ud800b", "a\udfffb"]


# The test client cannot encode a lone surrogate as UTF-8, so the body is sent as JSON
# text with every such character escaped (\ud800), as a real client would send it.
def send_json(method, url: str, body: dict):
    return method(url, content=json.dumps(body), headers={"content-type": "application/json"})


# R3: text PostgreSQL cannot store answers 422, never a 500 at commit.
@pytest.mark.parametrize("bad", UNSTORABLE)
def test_an_edit_with_unstorable_text_is_422(memo_case, bad):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    bodies = []
    body = edit_body(memo_case["document_id"])
    body["sections"][0]["claims"][0]["template"] = OVERVIEW_TEMPLATE + bad
    bodies.append(body)
    body = edit_body(memo_case["document_id"])
    body["reviewer"] = bad
    bodies.append(body)
    body = edit_body(memo_case["document_id"])
    body["comment"] = bad
    bodies.append(body)
    body = edit_body(memo_case["document_id"])
    body["sections"][1]["claims"][0]["citations"] = [{"ratio": bad}]
    bodies.append(body)
    for body in bodies:
        response = send_json(client.put, url, body)
        assert response.status_code == 422, response.text
    assert memo_row(UUID(memo_case["memo_id"])).version == 1


@pytest.mark.parametrize("bad", UNSTORABLE)
@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("field", ["reviewer", "comment"])
def test_a_decision_with_unstorable_text_is_422(memo_case, bad, action, field):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    body = approval(memo_case["case_id"], memo_case["memo_id"], comment="Fine.")
    body[field] = bad
    response = send_json(client.post, f"{url}/{action}", body)
    assert response.status_code == 422, response.text
    assert memo_row(UUID(memo_case["memo_id"])).status == "draft"


# R4: approval freezes only the text the reviewer saw.
VALUES_CHANGED = {
    "detail": "The memo's values changed since you opened it. Read it again before approving."
}


def test_the_memo_has_a_stable_rendered_hash(memo_case):
    first = get_memo(memo_case["case_id"], memo_case["memo_id"])
    second = get_memo(memo_case["case_id"], memo_case["memo_id"])
    assert len(first["rendered_hash"]) == 64
    assert first["rendered_hash"] == second["rendered_hash"]
    listed = client.get(f"/cases/{memo_case['case_id']}/memos").json()
    assert listed[0]["rendered_hash"] == first["rendered_hash"]


# Two ways the text changes after the reviewer opened the memo: a new document is still
# being read (a note is added to the text that would be frozen), or the loan request
# changed (the overview's amount).
def add_a_document_being_read(memo_case) -> None:
    content = (SAMPLES / NOTES_FILE).read_bytes()
    assert upload(memo_case["case_id"], content, NOTES_FILE).status_code == 202


def change_the_requested_amount(memo_case) -> None:
    with Session(engine) as session:
        query = update(CaseRow).where(CaseRow.id == UUID(memo_case["case_id"]))
        session.execute(query.values(requested_amount=Decimal("300000")))
        session.commit()


@pytest.mark.parametrize("change", [add_a_document_being_read, change_the_requested_amount])
def test_approve_with_an_old_hash_is_409_and_with_the_new_one_200(memo_case, change):
    case_id = memo_case["case_id"]
    memo_id = memo_case["memo_id"]
    opened = get_memo(case_id, memo_id)

    change(memo_case)
    changed = get_memo(case_id, memo_id)
    assert changed["rendered_hash"] != opened["rendered_hash"], "setup: the text did not change"
    assert changed["can_approve"] is True, changed["problems"]

    url = memo_url(case_id, memo_id)
    old = decision(opened["version"], None, opened["rendered_hash"])
    response = client.post(f"{url}/approve", json=old)
    assert (response.status_code, response.json()) == (409, VALUES_CHANGED)
    assert memo_row(UUID(memo_id)).status == "draft"
    assert approval_rows(UUID(memo_id)) == []

    new = decision(changed["version"], None, changed["rendered_hash"])
    response = client.post(f"{url}/approve", json=new)
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["rendered_hash"] == changed["rendered_hash"]
    assert approved["sections"] == changed["sections"]
    assert approved["notes"] == changed["notes"]


def test_approve_without_a_hash_is_422(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.post(f"{url}/approve", json=decision())
    assert response.status_code == 422, response.text
    assert memo_row(UUID(memo_case["memo_id"])).status == "draft"


@pytest.mark.parametrize("bad_hash", ["", "abc", "g" * 64, "A" * 64])
def test_approve_with_a_malformed_hash_is_422(memo_case, bad_hash):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.post(f"{url}/approve", json=decision(1, None, bad_hash))
    assert response.status_code == 422, response.text


# ---------- "No risks found" (2026-12-25) ----------


# The edit of a memo whose "From the documents" is the review's "no risks" claim.
def no_risks_edit(document_id) -> dict:
    body = edit_body(document_id)
    body["sections"][2] = no_risks_section([[document_id, 1]])
    return body


def test_a_person_may_keep_the_no_risks_claim(memo_case):
    body = no_risks_edit(memo_case["document_id"])
    with Session(engine) as session:
        session.get(MemoRow, memo_case["memo_id"]).sections = body["sections"]
        session.commit()
    memo = get_memo(memo_case["case_id"], memo_case["memo_id"])
    assert memo["problems"] == []
    assert memo["can_approve"] is True
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.put(url, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["sections"][2]["claims"][0]["text"] == NO_RISKS_TEMPLATE


# A memo with a real risk cannot be edited into "no risks found".
def test_a_person_may_not_write_the_no_risks_claim(memo_case):
    url = memo_url(memo_case["case_id"], memo_case["memo_id"])
    response = client.put(url, json=no_risks_edit(memo_case["document_id"]))
    assert response.status_code == 422
    assert response.json()["detail"]["problems"] == [
        "From the documents: claim 1 says that no risks were found; "
        "only a review that found none may"
    ]
    assert memo_row(memo_case["memo_id"]).version == 1
