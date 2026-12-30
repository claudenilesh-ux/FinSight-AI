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


# ---------- Trends over years (spec 13a) ----------

THREE_YEAR_FILE = "dubai-star-profit-and-loss-3-years.pdf"
DUBAI_STAR_2025_FILES = [
    "dubai-star-balance-sheet-2025.pdf",
    "dubai-star-profit-and-loss-2025.pdf",
    "dubai-star-cash-flow-2025.pdf",
]
AL_NOOR_FILES = [
    "1-balance-sheet.pdf",
    "2-profit-and-loss.pdf",
    "3-cash-flow.pdf",
    "4-draft-summary.pdf",
]
# The expected points of each figure, oldest year first, and the change from the oldest
# to the latest year (the Evals table of spec 13a).
EXPECTED_TRENDS = [
    {
        "name": "revenue",
        "amounts": {2023: "3200000", 2024: "3800000", 2025: "4200000"},
        "percent": "31.3",
    },
    {
        "name": "net_profit",
        "amounts": {2023: "250000", 2024: "445000", 2025: "560000"},
        "percent": "124.0",
    },
]


# Create a case and upload its files; return the case id and the id of each file.
def case_with_files(api, filenames: list[str], company_name: str = "Dubai Star Trading LLC"):
    case_id = create_case(api, company_name)
    document_ids = {}
    for filename in filenames:
        uploaded = upload_sample(api, case_id, filename)
        assert uploaded.status_code == 202, f"upload of {filename}: {uploaded.text[:300]}"
        document_ids[filename] = uploaded.json()["id"]
    return case_id, document_ids


def get_trends(api, case_id: str) -> dict:
    documents = wait_for_documents(api, case_id)
    for document in documents:
        assert document["status"] == "ready", f"not ready: {document}"
    response = api.get(f"/cases/{case_id}/trends")
    assert response.status_code == 200, f"trends answered {response.status_code}: {response.text[:300]}"
    return response.json()


def assert_no_trends(trends: dict, label: str) -> None:
    assert trends["figures"] == [], f"{label}: figures {trends['figures']}"
    assert trends["skipped_figures"] == [], f"{label}: skipped {trends['skipped_figures']}"


# Each figure as the values that must be the same in two cases (not where it was read).
def comparable_figures(analysis: dict) -> dict:
    found = {}
    for figure in analysis["figures"]:
        found[figure["name"]] = {
            "status": figure["status"],
            "amount": figure["amount"],
            "currency": figure["currency"],
            "year": figure["year"],
            "period": figure["period"],
        }
    return found


def ratio_values_only(analysis: dict) -> dict:
    found = {}
    for ratio in analysis["ratios"]:
        found[ratio["name"]] = ratio["value"]
    return found


def assert_same_results(api, first_case: str, second_case: str, label: str) -> None:
    first = get_analysis(api, first_case)
    second = get_analysis(api, second_case)
    first_figures = comparable_figures(first)
    second_figures = comparable_figures(second)
    assert sorted(first_figures) == sorted(second_figures), f"{label}: figure names differ"
    for name in first_figures:
        message = f"{label}: {name} is {first_figures[name]}, not {second_figures[name]}"
        assert first_figures[name] == second_figures[name], message
    assert ratio_values_only(first) == ratio_values_only(second), label


def story_a_three_year_statement_shows_its_trends(api):
    """T1: a statement with three year columns gives revenue and net profit for 2023-2025, with the change and the page of every amount"""
    case_id, document_ids = case_with_files(api, [THREE_YEAR_FILE])
    document_id = document_ids[THREE_YEAR_FILE]
    trends = get_trends(api, case_id)

    names = []
    for figure in trends["figures"]:
        names.append(figure["name"])
    assert names == ["revenue", "net_profit"], names
    assert trends["skipped_figures"] == [], trends["skipped_figures"]
    assert trends["documents_processing"] == 0
    assert trends["documents_failed"] == 0

    for index in range(len(EXPECTED_TRENDS)):
        expected = EXPECTED_TRENDS[index]
        figure = trends["figures"][index]
        label = expected["name"]
        assert figure["currency"] == "AED", f"{label}: {figure['currency']}"
        assert figure["skipped"] == [], f"{label}: {figure['skipped']}"

        years = []
        for point in figure["points"]:
            years.append(point["year"])
            assert point["amount"] == expected["amounts"][point["year"]], f"{label}: {point}"
            # Every amount cites page 1 of the file it was read from.
            assert point["document_id"] == document_id, f"{label}: {point}"
            assert point["filename"] == THREE_YEAR_FILE, f"{label}: {point}"
            assert point["page_number"] == 1, f"{label}: {point}"
        assert years == [2023, 2024, 2025], f"{label}: years {years}"

        expected_change = {
            "from_year": 2023,
            "to_year": 2025,
            "percent": expected["percent"],
            "direction": "up",
        }
        assert figure["change"] == expected_change, f"{label}: {figure['change']}"

    # The page that a point names must really contain its amount.
    pages = api.get(f"/cases/{case_id}/documents/{document_id}/pages").json()
    assert "3,200,000" in pages[0]["text"]
    assert "250,000" in pages[0]["text"]

    missing = api.get("/cases/00000000-0000-0000-0000-000000000000/trends")
    assert missing.status_code == 404, missing.text[:300]


def story_older_years_change_no_latest_figure(api):
    """T2: the 3-year statement gives the same latest figures and ratios as the 2025 statements"""
    # The 3-year file alone against the 2025 profit and loss alone.
    three_years, _ = case_with_files(api, [THREE_YEAR_FILE])
    one_year, _ = case_with_files(api, ["dubai-star-profit-and-loss-2025.pdf"])
    assert_same_results(api, three_years, one_year, "3-year file against the 2025 file")

    # The 3-year file added to the three 2025 statements changes nothing.
    with_three_years, _ = case_with_files(api, [THREE_YEAR_FILE] + DUBAI_STAR_2025_FILES)
    only_2025, _ = case_with_files(api, DUBAI_STAR_2025_FILES)
    assert_same_results(api, with_three_years, only_2025, "with the 3-year file against without")


def story_one_year_statements_give_no_trends(api):
    """T3: the 2025 statements and the four Al Noor files show one year only, so no trend and nothing skipped"""
    dubai_star, _ = case_with_files(api, DUBAI_STAR_2025_FILES)
    assert_no_trends(get_trends(api, dubai_star), "Dubai Star 2025")

    al_noor, _ = case_with_files(api, AL_NOOR_FILES, "Al Noor Foods LLC")
    assert_no_trends(get_trends(api, al_noor), "Al Noor")


def story_trends_stay_in_their_case(api):
    """T4: the trends of one case never use another case's documents"""
    case_a, _ = case_with_files(api, [THREE_YEAR_FILE])
    trends_a = get_trends(api, case_a)
    assert len(trends_a["figures"]) == 2, trends_a

    case_b, _ = case_with_files(api, DUBAI_STAR_2025_FILES)
    assert_no_trends(get_trends(api, case_b), "case B")
    assert get_trends(api, case_a) == trends_a


# ---- Spec 19: delete a case ----

def story_a_deleted_case_leaves_another_case_alone(api):
    """D1: a case is deleted with everything in it; a case with the same file keeps its results."""
    deleted_case = create_case(api)
    kept_case = create_case(api)
    for case_id in (deleted_case, kept_case):
        upload_sample(api, case_id, "dubai-star-trading-2025.pdf")
        wait_for_documents(api, case_id)
    before = api.get(f"/cases/{kept_case}/analysis").json()

    response = api.delete(f"/cases/{deleted_case}")
    assert response.status_code == 204, response.text
    assert response.content == b""

    for part in ("", "/documents", "/analysis", "/audit-events"):
        gone = api.get(f"/cases/{deleted_case}{part}")
        assert gone.status_code == 404, f"{part}: {gone.status_code}"
    listed = [case["id"] for case in api.get("/cases").json()]
    assert deleted_case not in listed
    assert kept_case in listed
    assert api.delete(f"/cases/{deleted_case}").status_code == 404

    assert len(api.get(f"/cases/{kept_case}/documents").json()) == 1
    assert api.get(f"/cases/{kept_case}/analysis").json() == before
