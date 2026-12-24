# The end-to-end suite: complete stories, told through the real API.
#
# Add a story by writing a function whose name starts with "story_".
# Its first line describes it. A failed assert means the story failed.

import json
import time
from pathlib import Path

SAMPLES = Path(__file__).parents[1] / "samples"

NEW_CASE = {
    "company_name": "Dubai Star Trading LLC",
    "requested_amount": "250000",
    "currency": "AED",
    "loan_months": 36,
    "interest_rate": "8",
}


def create_case(api, company_name: str = "Dubai Star Trading LLC") -> str:
    response = api.post("/cases", json={**NEW_CASE, "company_name": company_name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload_sample(api, case_id: str, filename: str):
    content = (SAMPLES / filename).read_bytes()
    return api.post(f"/cases/{case_id}/documents", files={"file": (filename, content)})


# Since spec 04 an upload answers 202 and a worker reads the pages in the background.
# Wait until no document of the case is still "queued" or "processing".
def wait_for_documents(api, case_id: str, seconds: int = 30) -> list[dict]:
    deadline = time.monotonic() + seconds
    while True:
        documents = api.get(f"/cases/{case_id}/documents").json()
        unfinished = []
        for document in documents:
            if document["status"] in ("queued", "processing"):
                unfinished.append(document["filename"])
        if not unfinished:
            return documents
        assert time.monotonic() < deadline, f"still processing after {seconds} s: {unfinished}"
        time.sleep(0.3)


def get_analysis(api, case_id: str) -> dict:
    wait_for_documents(api, case_id)
    response = api.get(f"/cases/{case_id}/analysis")
    assert response.status_code == 200, response.text
    return response.json()


def story_analyst_reviews_a_case(api):
    """An analyst opens a case, uploads a PDF and follows a figure back to its page."""
    case_id = create_case(api)
    listed_ids = [case["id"] for case in api.get("/cases").json()]
    assert case_id in listed_ids

    uploaded = upload_sample(api, case_id, "dubai-star-trading-2025.pdf")
    assert uploaded.status_code == 202, uploaded.text

    revenue = None
    for figure in get_analysis(api, case_id)["figures"]:
        if figure["name"] == "revenue":
            revenue = figure
    assert revenue["amount"] == "4200000"

    # The page that the figure names must really contain the amount.
    pages = api.get(f"/cases/{case_id}/documents/{revenue['document_id']}/pages").json()
    page = pages[revenue["page_number"] - 1]
    assert "4,200,000" in page["text"]

    # The app never decides about the credit.
    assert api.get(f"/cases/{case_id}").json()["status"] == "draft"


def story_cases_stay_separate(api):
    """One case never sees the documents or figures of another case."""
    first_case = create_case(api)
    second_case = create_case(api)
    document_id = upload_sample(api, first_case, "dubai-star-trading-2025.pdf").json()["id"]
    wait_for_documents(api, first_case)

    assert api.get(f"/cases/{second_case}/documents").json() == []
    stolen = api.get(f"/cases/{second_case}/documents/{document_id}/pages")
    assert stolen.status_code == 404
    for ratio in get_analysis(api, second_case)["ratios"]:
        assert ratio["value"] is None


def story_bad_files_change_nothing(api):
    """A file that is not a PDF and a repeated file are refused, and the results stay the same."""
    case_id = create_case(api, "Al Noor Foods LLC")
    assert upload_sample(api, case_id, "1-balance-sheet.pdf").status_code == 202
    before = get_analysis(api, case_id)

    fake = api.post(f"/cases/{case_id}/documents", files={"file": ("fake.pdf", b"not a pdf")})
    assert fake.status_code == 422
    assert upload_sample(api, case_id, "1-balance-sheet.pdf").status_code == 409

    assert len(api.get(f"/cases/{case_id}/documents").json()) == 1
    assert get_analysis(api, case_id) == before


def story_documents_of_two_companies_are_not_mixed(api):
    """Al Noor's balance sheet and Dubai Star's cash flow never give ratios together."""
    case_id = create_case(api, "Al Noor Foods LLC")
    assert upload_sample(api, case_id, "1-balance-sheet.pdf").status_code == 202
    assert upload_sample(api, case_id, "dubai-star-cash-flow-2025.pdf").status_code == 202
    analysis = get_analysis(api, case_id)

    checks = {check["filename"]: check for check in analysis["documents"]}
    assert checks["1-balance-sheet.pdf"]["use_for_calculations"] is True
    assert checks["dubai-star-cash-flow-2025.pdf"]["ownership"] == "mismatch"
    assert checks["dubai-star-cash-flow-2025.pdf"]["use_for_calculations"] is False

    ratios = {ratio["name"]: ratio for ratio in analysis["ratios"]}
    assert ratios["current_ratio"]["value"] == "1.10"  # Al Noor's own balance sheet.
    for name in ("debt_service_coverage", "overdue_share"):
        assert ratios[name]["value"] is None
        assert ratios[name]["needs_review"] is None
    assert len(analysis["warnings"]) == 1


# ---- Spec 02: health check, document delete, case list paging ----


def find_by_name(items: list[dict], name: str) -> dict:
    for item in items:
        if item["name"] == name:
            return item
    raise AssertionError(f"{name} not found")


def delete_document(api, case_id: str, document_id: str):
    return api.delete(f"/cases/{case_id}/documents/{document_id}")


def story_health_checks_the_database(api):
    """The health check says the database and the job queue are reachable."""
    response = api.get("/health")
    assert response.status_code == 200, response.text
    expected = {"status": "ok", "service": "finsight-ai", "database": "ok", "queue": "ok"}
    assert response.json() == expected


def story_analyst_deletes_a_wrong_document(api):
    """Deleting another company's file removes its warning; deleting all files empties the results."""
    case_id = create_case(api, "Al Noor Foods LLC")
    balance_sheet = upload_sample(api, case_id, "1-balance-sheet.pdf").json()["id"]
    cash_flow = upload_sample(api, case_id, "dubai-star-cash-flow-2025.pdf").json()["id"]

    before = get_analysis(api, case_id)
    assert len(before["warnings"]) == 1
    # 880,000 / 800,000 worked out by hand from samples/make_sample.py.
    assert find_by_name(before["ratios"], "current_ratio")["value"] == "1.10"

    # Delete the other company's cash flow.
    deleted = delete_document(api, case_id, cash_flow)
    assert deleted.status_code == 204, deleted.text
    assert deleted.content == b""
    after = get_analysis(api, case_id)
    assert after["warnings"] == []
    assert len(after["documents"]) == 1
    assert find_by_name(after["ratios"], "current_ratio")["value"] == "1.10"

    # Delete the balance sheet too: nothing is left to calculate with.
    assert delete_document(api, case_id, balance_sheet).status_code == 204
    empty = get_analysis(api, case_id)
    assert find_by_name(empty["ratios"], "current_ratio")["value"] is None
    assert api.get(f"/cases/{case_id}/documents").json() == []
    again = delete_document(api, case_id, balance_sheet)
    assert again.status_code == 404
    assert again.json()["detail"] == "Document not found"

    # The same file can be uploaded again after it was deleted.
    assert upload_sample(api, case_id, "1-balance-sheet.pdf").status_code == 202
    restored = get_analysis(api, case_id)
    assert find_by_name(restored["ratios"], "current_ratio")["value"] == "1.10"


def story_a_second_document_takes_over_a_figure(api):
    """When the document a figure came from is deleted, another document with that figure is used."""
    case_id = create_case(api)
    trading = upload_sample(api, case_id, "dubai-star-trading-2025.pdf").json()["id"]
    balance = upload_sample(api, case_id, "dubai-star-balance-sheet-2025.pdf").json()["id"]
    first = find_by_name(get_analysis(api, case_id)["figures"], "total_current_assets")
    assert first["document_id"] == trading

    assert delete_document(api, case_id, trading).status_code == 204
    second = find_by_name(get_analysis(api, case_id)["figures"], "total_current_assets")
    assert second["document_id"] == balance
    assert second["page_number"] == 1


def story_documents_cannot_be_deleted_through_another_case(api):
    """A document of one case cannot be deleted through another case's address."""
    owner_case = create_case(api)
    other_case = create_case(api)
    document_id = upload_sample(api, owner_case, "dubai-star-trading-2025.pdf").json()["id"]

    response = delete_document(api, other_case, document_id)
    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found"
    assert len(api.get(f"/cases/{owner_case}/documents").json()) == 1


# ---------- Scanned pages (spec 03a) ----------


def find_document(documents: list[dict], filename: str) -> dict:
    for document in documents:
        if document["filename"] == filename:
            return document
    raise AssertionError(f"no document named {filename}")


def ratio_values(analysis: dict) -> dict:
    found = {}
    for ratio in analysis["ratios"]:
        found[ratio["name"]] = (ratio["value"], ratio["needs_review"])
    return found


def story_a_scanned_statement_gives_the_same_ratios(api):
    """E1: a scanned statement is read by OCR and gives the text file's ratios, with its pages marked"""
    text_case = create_case(api)
    assert upload_sample(api, text_case, "dubai-star-trading-2025.pdf").status_code == 202
    scan_case = create_case(api)
    uploaded = upload_sample(api, scan_case, "dubai-star-trading-2025-scanned.pdf")
    assert uploaded.status_code == 202, uploaded.text
    document_id = uploaded.json()["id"]

    documents = wait_for_documents(api, scan_case, 60)
    scanned = find_document(documents, "dubai-star-trading-2025-scanned.pdf")
    assert scanned["status"] == "ready", scanned
    assert scanned["pages_read_by_ocr"] == [1, 2, 3]
    assert scanned["pages_without_ocr"] == []

    text_ratios = ratio_values(get_analysis(api, text_case))
    scan_analysis = get_analysis(api, scan_case)
    assert ratio_values(scan_analysis) == text_ratios
    # The figures behind the spec's example values (spec 03a, E1).
    assert text_ratios["debt_service_coverage"][0] == "1.89"
    assert text_ratios["current_ratio"][0] == "2.33"

    revenue = None
    for figure in scan_analysis["figures"]:
        if figure["name"] == "revenue":
            revenue = figure
    assert revenue["amount"] == "4200000"
    assert revenue["page_number"] == 2

    # One "ocr page:" line per page in the worker's log, never the text.
    log = api.lab.workers[0].log()
    lines = []
    for line in log.splitlines():
        if "ocr page:" in line and f"document_id={document_id}" in line:
            lines.append(line)
    assert len(lines) == 3, lines
    for number in (1, 2, 3):
        named = []
        for line in lines:
            if f"page={number} " in line:
                named.append(line)
        assert len(named) == 1, lines
    assert "4,200,000" not in "\n".join(lines)


def story_a_text_statement_is_not_read_by_ocr(api):
    """E2: a statement with a text layer is never read by OCR"""
    case_id = create_case(api)
    assert upload_sample(api, case_id, "dubai-star-trading-2025.pdf").status_code == 202
    documents = wait_for_documents(api, case_id)
    document = find_document(documents, "dubai-star-trading-2025.pdf")
    assert document["status"] == "ready", document
    assert document["pages_read_by_ocr"] == []
    assert document["pages_without_ocr"] == []


def story_case_list_pages(api):
    """The case list can be read page by page, newest first."""
    case_a = create_case(api, "Paging A LLC")
    case_b = create_case(api, "Paging B LLC")
    case_c = create_case(api, "Paging C LLC")

    # Other stories share this database, so compare with the full list.
    full_list = []
    for case in api.get("/cases?limit=100").json():
        full_list.append(case["id"])
    start = full_list.index(case_c)
    assert full_list[start : start + 3] == [case_c, case_b, case_a]

    for offset in (start, start + 2):
        page = api.get(f"/cases?limit=2&offset={offset}")
        assert page.status_code == 200, page.text
        page_ids = []
        for case in page.json():
            page_ids.append(case["id"])
        assert page_ids == full_list[offset : offset + 2]

    assert api.get("/cases?offset=100000").json() == []
    assert api.get("/cases?offset=-1").status_code == 422
    assert api.get("/cases?offset=100001").status_code == 422


# ---------- Audit log (spec 02b) ----------


def audit_events(api, case_id: str) -> list[dict]:
    response = api.get(f"/cases/{case_id}/audit-events")
    assert response.status_code == 200, f"audit events answered {response.status_code}: {response.text[:300]}"
    return response.json()


def actions_of(events: list[dict]) -> list[str]:
    actions = []
    for event in events:
        actions.append(event["action"])
    return actions


# Ask a question and read the stream to its last event; return the final answer's status.
def ask_and_read_status(api, case_id: str, question: str) -> str:
    response = api.post(f"/cases/{case_id}/ask", json={"question": question})
    assert response.status_code == 200, response.text[:300]
    last_answer = None
    for block in response.text.replace("\r\n", "\n").split("\n\n"):
        lines = block.split("\n")
        if "event: answer" in lines or "event:answer" in lines:
            for line in lines:
                if line.startswith("data:"):
                    last_answer = json.loads(line[len("data:"):].strip())
    assert last_answer is not None, f"the stream has no answer event: {response.text[:300]}"
    return last_answer["status"]


def story_the_case_history_records_each_action(api):
    """A1: create, two uploads, a delete, a question and an explanation each leave one event, newest first."""
    case_id = create_case(api)
    upload_sample(api, case_id, "dubai-star-trading-2025.pdf")
    notes = upload_sample(api, case_id, "dubai-star-notes-2025.pdf").json()["id"]
    wait_for_documents(api, case_id)
    assert delete_document(api, case_id, notes).status_code == 204
    status = ask_and_read_status(api, case_id, "Which bank provides the working capital facility?")
    explained = api.post(f"/cases/{case_id}/ratios/current_ratio/explanation")
    assert explained.status_code == 200, explained.text[:300]
    explanation_status = explained.json()["status"]

    events = audit_events(api, case_id)
    expected = [
        "explanation_asked",
        "question_asked",
        "document_deleted",
        "document_uploaded",
        "document_uploaded",
        "case_created",
    ]
    assert actions_of(events) == expected, actions_of(events)
    assert events[0]["detail"] == f"current_ratio: {explanation_status}"
    assert events[1]["detail"] == status
    assert events[2]["detail"] == "dubai-star-notes-2025.pdf"
    assert events[2]["subject_id"] == notes
    for event in events:
        assert event["actor"] == "analyst"
    for index in range(1, len(events)):
        assert events[index - 1]["seq"] > events[index]["seq"], "seq is not strictly decreasing"


def story_a_case_history_shows_only_its_own_events(api):
    """A2: a second case's history has only its own case_created."""
    create_case(api)
    other = create_case(api)
    events = audit_events(api, other)
    assert actions_of(events) == ["case_created"], actions_of(events)
    assert events[0]["subject_id"] == other


def story_a_refused_duplicate_upload_leaves_no_event(api):
    """A3: the same file uploaded twice is refused (409) and recorded once."""
    case_id = create_case(api)
    assert upload_sample(api, case_id, "dubai-star-trading-2025.pdf").status_code == 202
    again = upload_sample(api, case_id, "dubai-star-trading-2025.pdf")
    assert again.status_code == 409, again.text[:300]
    events = audit_events(api, case_id)
    assert actions_of(events) == ["document_uploaded", "case_created"], actions_of(events)
