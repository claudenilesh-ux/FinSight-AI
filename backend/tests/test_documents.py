# Tests for uploading PDFs and reading their text.

from pathlib import Path
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient

import pdf.reader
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
