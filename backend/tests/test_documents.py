# Tests for uploading PDFs, reading their text and deleting them.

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


# A test that asks for "case_id" gets a fresh case from here.
@pytest.fixture
def case_id():
    return new_case()


# Each page's text is saved with the right page number.
def test_upload_keeps_each_figure_on_its_own_page(case_id):
    created = upload(case_id, SAMPLE)
    assert created.status_code == 201
    document = created.json()
    assert document["page_count"] == 3
    assert document["pages_without_text"] == []
    assert document["size_bytes"] == len(SAMPLE)
    assert client.get(f"/cases/{case_id}/documents").json() == [document]

    pages = client.get(f"/cases/{case_id}/documents/{document['id']}/pages").json()
    assert [page["page_number"] for page in pages] == [1, 2, 3]
    assert "2,300,000" in pages[0]["text"]
    assert "4,200,000" in pages[1]["text"] and "4,200,000" not in pages[0]["text"]
    assert "480,000" in pages[2]["text"]


# The empty second page must be reported.
def test_page_without_text_is_flagged(case_id):
    document = upload(case_id, make_pdf("Revenue 100", "", "Notes")).json()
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
# Runs once for each bad file above. Nothing may be saved.
def test_unreadable_file_is_rejected_and_not_stored(case_id, content, message):
    response = upload(case_id, content)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert client.get(f"/cases/{case_id}/documents").json() == []


# The limit is on the file, not on the whole request. The web app accepts a file of
# exactly 10 MB, so the API must accept it too, although the request is a little bigger.
def test_file_of_exactly_ten_megabytes_is_accepted(case_id):
    exactly = SAMPLE + b" " * (MAX_FILE_BYTES - len(SAMPLE))
    assert len(exactly) == 10_485_760
    assert upload(case_id, exactly).status_code == 201

    one_byte_more = exactly + b" "
    response = upload(case_id, one_byte_more)
    assert response.status_code == 413
    assert response.json()["detail"] == "The file is larger than 10 MB."


# Files that are too large or have too many pages are refused.
def test_size_and_page_limits(case_id, monkeypatch):
    too_big = SAMPLE + b" " * MAX_REQUEST_BYTES
    assert upload(case_id, too_big).status_code == 413

    monkeypatch.setattr(pdf.reader, "MAX_PAGES", 1)
    assert upload(case_id, make_pdf("One", "Two")).status_code == 422


# A new name does not help: the content is still the same.
def test_same_file_is_refused_twice_in_a_case_but_allowed_in_another(case_id):
    assert upload(case_id, SAMPLE).status_code == 201
    assert upload(case_id, SAMPLE, "renamed.pdf").status_code == 409
    assert upload(new_case(), SAMPLE).status_code == 201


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
def test_delete_removes_the_document_and_its_pages_only(case_id):
    kept = upload(case_id, SAMPLE).json()
    removed = upload(case_id, make_pdf("Page one", "Page two")).json()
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
def test_document_of_another_case_cannot_be_deleted(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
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
    assert upload(case_id, SAMPLE).status_code == 201


# R6: deleting another company's file removes its document check and its warning.
def test_analysis_forgets_a_deleted_document():
    case_id = new_case("Al Noor Foods LLC")
    upload(case_id, AL_NOOR_BALANCE_SHEET, "balance-sheet.pdf")
    wrong = upload(case_id, DUBAI_STAR_CASH_FLOW, "cash-flow.pdf").json()["id"]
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
def test_second_document_becomes_the_source_of_a_figure(case_id):
    trading = upload(case_id, SAMPLE).json()["id"]
    balance = upload(case_id, DUBAI_STAR_BALANCE_SHEET, "balance.pdf").json()["id"]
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
def test_delete_last_document_empties_the_analysis(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert delete(case_id, document_id).status_code == 204
    analysis = client.get(f"/cases/{case_id}/analysis").json()
    assert analysis["documents"] == []
    assert find_by_name(analysis["ratios"], "current_ratio")["value"] is None
    assert find_by_name(analysis["figures"], "total_current_assets")["status"] == "missing"
