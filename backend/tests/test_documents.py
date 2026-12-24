# Tests for uploading PDFs, reading their text and deleting them.
# An upload only saves the file and queues a job (spec 04). Tests that need the pages
# run that job at once with the process_now fixture (see conftest.py).

import logging
import time
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import pdf.reader
from database.connection import engine
from database.tables import DocumentRow, PageRow
from jobs.queue import get_queue
from main import app
from routes.documents import MAX_FILE_BYTES, MAX_REQUEST_BYTES

client = TestClient(app)

# Find the samples folder: from this file, go up to the project folder.
SAMPLES = Path(__file__).parents[2] / "samples"
SAMPLE = (SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()


# Build a small PDF in memory, with one page for each text.
def make_pdf(*page_texts: str, **save_options) -> bytes:
    with pymupdf.open() as pdf:
        for text in page_texts:
            page = pdf.new_page()
            if text:
                page.insert_text((60, 60), text)
        return pdf.tobytes(**save_options)


# Create a case and return its id.
def new_case(company_name: str = "Dubai Star Trading LLC") -> str:
    case = {
        "company_name": company_name,
        "requested_amount": "250000",
        "currency": "AED",
        "loan_months": 36,
        "interest_rate": "8",
    }
    return client.post("/cases", json=case).json()["id"]


# Upload a file to a case, like the web app does.
def upload(case_id, content: bytes, filename: str = "statement.pdf"):
    return client.post(f"/cases/{case_id}/documents", files={"file": (filename, content)})


# The document with this id, as the document list shows it now.
def find_document(case_id, document_id) -> dict:
    for document in client.get(f"/cases/{case_id}/documents").json():
        if document["id"] == document_id:
            return document
    raise AssertionError(f"Document {document_id} not found")


# Upload a file and run its background job at once, as the worker would.
# Returns the document after the job, with its pages read.
def upload_ready(process_now, case_id, content: bytes, filename: str = "statement.pdf") -> dict:
    response = upload(case_id, content, filename)
    assert response.status_code == 202
    document_id = response.json()["id"]
    assert process_now(document_id) == "ready"
    return find_document(case_id, document_id)


# Set a document's status straight in the table, to test what the routes do with it.
def set_status(document_id, status: str) -> None:
    with Session(engine) as session:
        document = session.get(DocumentRow, UUID(str(document_id)))
        document.status = status
        session.commit()


# A test that asks for "case_id" gets a fresh case from here.
@pytest.fixture
def case_id():
    return new_case()


# Each page's text is saved with the right page number.
def test_upload_keeps_each_figure_on_its_own_page(case_id, process_now):
    created = upload(case_id, SAMPLE)
    assert created.status_code == 202
    assert process_now(created.json()["id"]) == "ready"
    document = find_document(case_id, created.json()["id"])
    assert document["status"] == "ready"
    assert document["page_count"] == 3
    assert document["pages_without_text"] == []
    assert document["size_bytes"] == len(SAMPLE)
    assert client.get(f"/cases/{case_id}/documents").json() == [document]

    pages = client.get(f"/cases/{case_id}/documents/{document['id']}/pages").json()
    assert [page["page_number"] for page in pages] == [1, 2, 3]
    assert "2,300,000" in pages[0]["text"]
    assert "4,200,000" in pages[1]["text"] and "4,200,000" not in pages[0]["text"]
    assert "480,000" in pages[2]["text"]


# The empty second page must be reported once the pages are read.
def test_page_without_text_is_flagged(case_id, process_now):
    document = upload_ready(process_now, case_id, make_pdf("Revenue 100", "", "Notes"))
    assert document["pages_without_text"] == [2]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "not a PDF"),
        (b"PK\x03\x04 pretending to be a PDF", "not a PDF"),
        (b"%PDF-1.7\nnothing useful here", "cannot be read"),
        (
            make_pdf("Secret", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y"),
            "password protected",
        ),
    ],
    ids=["empty", "zip", "damaged", "locked"],
)
# Runs once for each bad file above. Nothing may be saved or queued.
def test_unreadable_file_is_rejected_and_not_stored(case_id, content, message, fake_queue):
    response = upload(case_id, content)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert client.get(f"/cases/{case_id}/documents").json() == []
    assert fake_queue.enqueued == []


# The limit is on the file, not on the whole request. The web app accepts a file of
# exactly 10 MB, so the API must accept it too, although the request is a little bigger.
def test_file_of_exactly_ten_megabytes_is_accepted(case_id):
    exactly = SAMPLE + b" " * (MAX_FILE_BYTES - len(SAMPLE))
    assert len(exactly) == 10_485_760
    assert upload(case_id, exactly).status_code == 202

    one_byte_more = exactly + b" "
    response = upload(case_id, one_byte_more)
    assert response.status_code == 413
    assert response.json()["detail"] == "The file is larger than 10 MB."


# Files that are too large or have too many pages are refused.
def test_size_and_page_limits(case_id, monkeypatch, fake_queue):
    too_big = SAMPLE + b" " * MAX_REQUEST_BYTES
    assert upload(case_id, too_big).status_code == 413

    monkeypatch.setattr(pdf.reader, "MAX_PAGES", 1)
    response = upload(case_id, make_pdf("One", "Two"))
    assert response.status_code == 422
    assert response.json()["detail"] == "The PDF must have 1 to 1 pages."
    assert fake_queue.enqueued == []


# A library problem that is not about the file (here: out of memory) is not
# "damaged": the upload answers 503 and asks to try again, and nothing is queued.
def test_upload_answers_503_when_the_pdf_library_fails(case_id, monkeypatch, fake_queue, caplog):
    content = make_pdf("Revenue 100")

    def broken_open(*arguments, **options):
        raise pymupdf.mupdf.FzErrorSystem("made-up error from the test")

    monkeypatch.setattr(pymupdf, "open", broken_open)
    with caplog.at_level(logging.WARNING, logger="routes.documents"):
        response = upload(case_id, content)
    # The log names the error, but never its message (it could hold text from the file).
    assert "FzErrorSystem" in caplog.text
    assert "made-up error" not in caplog.text
    assert response.status_code == 503
    assert response.json()["detail"] == "The PDF could not be read right now. Try again."
    assert fake_queue.enqueued == []


# A plain RuntimeError from the library: code 7 means the file is damaged (422),
# another code means the library itself failed (503).
@pytest.mark.parametrize(
    "message, expected_status",
    [("code=7: Invalid number of pages", 422), ("code=2: out of memory", 503)],
)
def test_upload_with_a_plain_library_runtime_error(case_id, monkeypatch, fake_queue, message, expected_status):
    content = make_pdf("Revenue 100")

    def broken_open(*arguments, **options):
        raise RuntimeError(message)

    monkeypatch.setattr(pymupdf, "open", broken_open)
    response = upload(case_id, content)
    assert response.status_code == expected_status
    assert fake_queue.enqueued == []


# A limit in the file (for example "nesting too deep") is about the file, not the
# computer: the upload answers 422 "damaged", not 503 "try again" (review R-18).
def test_upload_with_a_library_limit_error_is_damaged(case_id, monkeypatch, fake_queue):
    content = make_pdf("Revenue 100")

    def broken_open(*arguments, **options):
        raise pymupdf.mupdf.FzErrorLimit("made-up error from the test")

    monkeypatch.setattr(pymupdf, "open", broken_open)
    response = upload(case_id, content)
    assert response.status_code == 422
    assert response.json()["detail"] == "The PDF is damaged and cannot be read."
    assert fake_queue.enqueued == []


# A new name does not help: the content is still the same.
# The first copy is still "queued" (no job has run), and the second is refused anyway.
def test_same_file_is_refused_twice_in_a_case_but_allowed_in_another(case_id, fake_queue):
    first = upload(case_id, SAMPLE)
    assert first.status_code == 202
    assert first.json()["status"] == "queued"
    second = upload(case_id, SAMPLE, "renamed.pdf")
    assert second.status_code == 409
    assert second.json()["detail"] == "This file is already attached to the case."
    # The refused copy is not queued.
    assert fake_queue.enqueued == [UUID(first.json()["id"])]
    assert upload(new_case(), SAMPLE).status_code == 202


# One case must never show a document of another case.
def test_document_is_not_reachable_through_another_case(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    other = f"/cases/{new_case()}/documents/{document_id}"
    assert client.get(f"{other}/pages").status_code == 404


# You cannot upload to a case that does not exist.
def test_unknown_case_is_404():
    assert upload(uuid4(), SAMPLE).status_code == 404
    assert client.get(f"/cases/{uuid4()}/documents").status_code == 404


# A dangerous file name is cut down to its last part, so it cannot point to other folders.
def test_filename_is_only_a_label(case_id):
    assert upload(case_id, SAMPLE, "../../etc/passwd.pdf").json()["filename"] == "passwd.pdf"


# ---- Deleting a document ----

# The balance sheet of Al Noor and the cash flow of another company (Dubai Star).
AL_NOOR_BALANCE_SHEET = (SAMPLES / "1-balance-sheet.pdf").read_bytes()
DUBAI_STAR_CASH_FLOW = (SAMPLES / "dubai-star-cash-flow-2025.pdf").read_bytes()
DUBAI_STAR_BALANCE_SHEET = (SAMPLES / "dubai-star-balance-sheet-2025.pdf").read_bytes()


def delete(case_id, document_id):
    return client.delete(f"/cases/{case_id}/documents/{document_id}")


# Count the saved pages of one document, straight from the table.
def count_pages(document_id) -> int:
    with Session(engine) as session:
        query = select(func.count()).where(PageRow.document_id == UUID(str(document_id)))
        return session.scalar(query)


# Count the saved documents of one case, straight from the table.
def count_documents(case_id) -> int:
    with Session(engine) as session:
        query = select(func.count()).where(DocumentRow.case_id == UUID(str(case_id)))
        return session.scalar(query)


# Find one figure or ratio in the analysis by its name.
def find_by_name(items: list[dict], name: str) -> dict:
    for item in items:
        if item["name"] == name:
            return item
    raise AssertionError(f"{name} not found")


# R4: the document and its pages are gone; the other document is untouched.
def test_delete_removes_the_document_and_its_pages_only(case_id, process_now):
    kept = upload_ready(process_now, case_id, SAMPLE)
    removed = upload_ready(process_now, case_id, make_pdf("Page one", "Page two"))
    assert count_pages(removed["id"]) == 2

    response = delete(case_id, removed["id"])
    assert response.status_code == 204
    assert response.content == b""

    assert count_pages(removed["id"]) == 0
    assert count_pages(kept["id"]) == 3
    assert client.get(f"/cases/{case_id}/documents").json() == [kept]


# R5 (1): an unknown case is checked first, even with a real document id.
def test_delete_with_unknown_case_is_404_and_deletes_nothing(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    response = delete(uuid4(), document_id)
    assert response.status_code == 404
    assert response.json()["detail"] == "Case not found"
    assert count_documents(case_id) == 1


# R5 (2): an unknown document in a real case.
def test_delete_with_unknown_document_is_404_and_deletes_nothing(case_id):
    upload(case_id, SAMPLE)
    response = delete(case_id, uuid4())
    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found"
    assert count_documents(case_id) == 1


# R5 (3): a document of another case looks exactly like one that does not exist.
def test_document_of_another_case_cannot_be_deleted(case_id, process_now):
    document_id = upload_ready(process_now, case_id, SAMPLE)["id"]
    response = delete(new_case(), document_id)
    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found"
    assert count_documents(case_id) == 1
    assert count_pages(document_id) == 3


# Deleting twice: the second time the document is already gone.
def test_delete_twice_is_404_the_second_time(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert delete(case_id, document_id).status_code == 204
    second = delete(case_id, document_id)
    assert second.status_code == 404
    assert second.json()["detail"] == "Document not found"


# Text that is not an id gives 422, as for the other endpoints.
def test_delete_with_malformed_ids_is_422(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert delete("not-a-uuid", document_id).status_code == 422
    assert delete(case_id, "not-a-uuid").status_code == 422
    assert count_documents(case_id) == 1


# R7: after a delete the same file can be uploaded again.
def test_same_file_can_be_uploaded_again_after_delete(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert delete(case_id, document_id).status_code == 204
    assert upload(case_id, SAMPLE).status_code == 202


# R6: deleting another company's file removes its document check and its warning.
def test_analysis_forgets_a_deleted_document(process_now):
    case_id = new_case("Al Noor Foods LLC")
    upload_ready(process_now, case_id, AL_NOOR_BALANCE_SHEET, "balance-sheet.pdf")
    wrong = upload_ready(process_now, case_id, DUBAI_STAR_CASH_FLOW, "cash-flow.pdf")["id"]
    before = client.get(f"/cases/{case_id}/analysis").json()
    assert len(before["warnings"]) == 1
    assert len(before["documents"]) == 2

    assert delete(case_id, wrong).status_code == 204
    after = client.get(f"/cases/{case_id}/analysis").json()
    assert after["warnings"] == []
    assert len(after["documents"]) == 1
    assert after["documents"][0]["document_id"] != wrong
    # 880,000 / 800,000, worked out by hand from samples/make_sample.py.
    assert find_by_name(after["ratios"], "current_ratio")["value"] == "1.10"


# R6: when the source of a figure is deleted, another document with that figure is used.
def test_second_document_becomes_the_source_of_a_figure(case_id, process_now):
    trading = upload_ready(process_now, case_id, SAMPLE)["id"]
    balance = upload_ready(process_now, case_id, DUBAI_STAR_BALANCE_SHEET, "balance.pdf")["id"]
    analysis = client.get(f"/cases/{case_id}/analysis").json()
    assert find_by_name(analysis["figures"], "total_current_assets")["document_id"] == trading

    assert delete(case_id, trading).status_code == 204
    analysis = client.get(f"/cases/{case_id}/analysis").json()
    figure = find_by_name(analysis["figures"], "total_current_assets")
    assert figure["document_id"] == balance
    assert figure["page_number"] == 1
    for figure in analysis["figures"]:
        assert figure["document_id"] != trading


# Deleting the last document leaves the case like a new one: no checks, no figures found.
def test_delete_last_document_empties_the_analysis(case_id, process_now):
    document_id = upload_ready(process_now, case_id, SAMPLE)["id"]
    assert delete(case_id, document_id).status_code == 204
    analysis = client.get(f"/cases/{case_id}/analysis").json()
    assert analysis["documents"] == []
    assert find_by_name(analysis["ratios"], "current_ratio")["value"] is None
    assert find_by_name(analysis["figures"], "total_current_assets")["status"] == "missing"


# ---- Background processing (spec 04) ----


# Stands in for the page reader: an upload must never call it.
def must_not_read_pages(content: bytes) -> list[pdf.reader.PageRead]:
    raise AssertionError("The upload read the page text.")


# R1: the upload answers 202 with a queued document and reads no page text.
def test_upload_answers_202_with_a_queued_document(case_id, monkeypatch, fake_queue):
    monkeypatch.setattr(pdf.reader, "read_document", must_not_read_pages)
    response = upload(case_id, SAMPLE)
    assert response.status_code == 202
    document = response.json()
    assert document["status"] == "queued"
    assert document["page_count"] is None
    assert document["pages_without_text"] == []
    assert document["tries"] == 0
    assert document["error"] is None
    assert document["processed_at"] is None
    assert document["size_bytes"] == len(SAMPLE)
    # No page is saved, and the list shows the same queued document.
    assert count_pages(document["id"]) == 0
    assert client.get(f"/cases/{case_id}/documents").json() == [document]


# Spec 05 R23: a document also shows its search index state. A new upload is
# "waiting" with no chunks; after the index job it is "indexed" with its chunk count.
def test_document_shows_its_search_index_state(case_id, process_now, index_now):
    document = upload(case_id, SAMPLE).json()
    assert document["search_status"] == "waiting"
    assert document["search_error"] is None
    assert document["chunk_count"] is None

    assert process_now(document["id"]) == "ready"
    assert find_document(case_id, document["id"])["search_status"] == "waiting"

    assert index_now(document["id"]) == "indexed"
    indexed = find_document(case_id, document["id"])
    assert indexed["search_status"] == "indexed"
    assert indexed["search_error"] is None
    # dubai-star-trading-2025.pdf gives one chunk per page (spec 05, Chunking rules).
    assert indexed["chunk_count"] == 3
    # The other fields are unchanged by indexing.
    assert indexed["status"] == "ready"
    assert indexed["page_count"] == 3


# Spec 05 R23: a failed index shows its reason.
def test_document_shows_a_failed_search_index(case_id, process_now):
    document = upload_ready(process_now, case_id, SAMPLE)
    with Session(engine) as session:
        row = session.get(DocumentRow, UUID(document["id"]))
        row.search_status = "failed"
        row.search_error = "Search indexing failed. Ratios are not affected."
        session.commit()
    failed = find_document(case_id, document["id"])
    assert failed["search_status"] == "failed"
    assert failed["search_error"] == "Search indexing failed. Ratios are not affected."
    assert failed["chunk_count"] is None


# R3: the job is queued once, with the id of the saved document.
def test_upload_queues_the_saved_document(case_id, fake_queue):
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert fake_queue.enqueued == [UUID(document_id)]
    assert count_documents(case_id) == 1


# R3: the queue is down (fake). The upload still works and the document waits.
def test_upload_still_works_when_the_queue_is_down(case_id, fake_queue, caplog):
    fake_queue.reachable = False
    with caplog.at_level(logging.WARNING, logger="routes.documents"):
        response = upload(case_id, SAMPLE)
    assert response.status_code == 202
    document_id = response.json()["id"]
    assert find_document(case_id, document_id)["status"] == "queued"
    assert fake_queue.enqueued == []
    # One warning with the id only.
    warnings = []
    for record in caplog.records:
        if record.name == "routes.documents" and record.levelno == logging.WARNING:
            warnings.append(record.getMessage())
    assert warnings == [f"Document {document_id} was saved but not queued."]


# R3: the real queue, with Redis on a port where nothing listens.
# The upload answers 202 within 2 seconds and the document stays queued.
def test_upload_with_redis_on_a_closed_port_answers_within_2_seconds(case_id, monkeypatch, caplog):
    app.dependency_overrides.pop(get_queue)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/3")
    started = time.monotonic()
    with caplog.at_level(logging.WARNING):
        response = upload(case_id, SAMPLE)
    seconds = time.monotonic() - started
    assert response.status_code == 202
    assert seconds < 2
    document_id = response.json()["id"]
    assert find_document(case_id, document_id)["status"] == "queued"
    # The warnings name the document, and nothing from the file is in the log.
    assert f"Document {document_id} was saved but not queued." in caplog.text
    assert "2,300,000" not in caplog.text


# The pages endpoint gives [] until the document is ready, then the pages.
def test_pages_are_empty_until_the_document_is_ready(case_id, process_now):
    document_id = upload(case_id, SAMPLE).json()["id"]
    pages_url = f"/cases/{case_id}/documents/{document_id}/pages"
    response = client.get(pages_url)
    assert response.status_code == 200
    assert response.json() == []

    assert process_now(document_id) == "ready"
    assert len(client.get(pages_url).json()) == 3


# A document that is processing or failed shows no pages, even if old pages are saved.
@pytest.mark.parametrize("status", ["queued", "processing", "failed"])
def test_pages_of_an_unfinished_or_failed_document_are_empty(case_id, process_now, status):
    document_id = upload_ready(process_now, case_id, SAMPLE)["id"]
    set_status(document_id, status)
    assert count_pages(document_id) == 3
    pages = client.get(f"/cases/{case_id}/documents/{document_id}/pages")
    assert pages.status_code == 200
    assert pages.json() == []


# A file the worker cannot read shows as failed and can still be deleted.
def test_a_failed_document_is_listed_with_its_error_and_can_be_deleted(case_id, process_now, monkeypatch):
    document_id = upload(case_id, SAMPLE).json()["id"]
    monkeypatch.setattr(pdf.reader, "read_document", reader_that_refuses)
    assert process_now(document_id) == "failed"
    document = find_document(case_id, document_id)
    assert document["status"] == "failed"
    assert document["error"] == "The PDF is damaged and cannot be read."
    assert document["page_count"] is None
    assert delete(case_id, document_id).status_code == 204
    assert count_documents(case_id) == 0


# Stands in for the page reader: the file cannot be read.
def reader_that_refuses(content: bytes, ocr_on: bool = True) -> list[pdf.reader.PageRead]:
    raise ValueError("The PDF is damaged and cannot be read.")


# R11: delete works in every status, and the database removes the pages with it.
@pytest.mark.parametrize("status", ["queued", "processing", "ready", "failed"])
def test_delete_works_in_every_status(case_id, process_now, status):
    kept = upload_ready(process_now, case_id, DUBAI_STAR_BALANCE_SHEET, "kept.pdf")
    document_id = upload_ready(process_now, case_id, SAMPLE)["id"]
    set_status(document_id, status)
    assert count_pages(document_id) == 3

    assert delete(case_id, document_id).status_code == 204
    assert count_pages(document_id) == 0
    assert client.get(f"/cases/{case_id}/documents").json() == [kept]
    assert count_pages(kept["id"]) == 1


# R11: a document deleted before its job runs: the job finds nothing to do.
def test_a_job_for_a_deleted_document_is_gone(case_id, process_now):
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert delete(case_id, document_id).status_code == 204
    assert process_now(document_id) == "gone"
    assert count_pages(document_id) == 0
