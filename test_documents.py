from pathlib import Path
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient

import documents
from main import app

client = TestClient(app)

SAMPLE = Path("samples/dubai-star-trading-2025.pdf").read_bytes()


def make_pdf(*page_texts: str, **save_options) -> bytes:
    with pymupdf.open() as pdf:
        for text in page_texts:
            page = pdf.new_page()
            if text:
                page.insert_text((60, 60), text)
        return pdf.tobytes(**save_options)


def new_case() -> str:
    case = {"company_name": "Dubai Star Trading LLC", "requested_amount": "1", "currency": "AED"}
    return client.post("/cases", json=case).json()["id"]


def upload(case_id, content: bytes, filename: str = "statement.pdf"):
    return client.post(f"/cases/{case_id}/documents", files={"file": (filename, content)})


@pytest.fixture
def case_id():
    return new_case()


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
def test_unreadable_file_is_rejected_and_not_stored(case_id, content, message):
    response = upload(case_id, content)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert client.get(f"/cases/{case_id}/documents").json() == []


def test_size_and_page_limits(case_id, monkeypatch):
    too_big = SAMPLE + b" " * documents.MAX_UPLOAD_BYTES
    assert upload(case_id, too_big).status_code == 413

    monkeypatch.setattr(documents, "MAX_PAGES", 1)
    assert upload(case_id, make_pdf("One", "Two")).status_code == 422


def test_same_file_is_refused_twice_in_a_case_but_allowed_in_another(case_id):
    assert upload(case_id, SAMPLE).status_code == 201
    assert upload(case_id, SAMPLE, "renamed.pdf").status_code == 409
    assert upload(new_case(), SAMPLE).status_code == 201


def test_document_is_not_reachable_through_another_case(case_id):
    document_id = upload(case_id, SAMPLE).json()["id"]
    other = f"/cases/{new_case()}/documents/{document_id}"
    assert client.get(f"{other}/pages").status_code == 404
    assert client.get(f"{other}/analysis").status_code == 404


def test_unknown_case_is_404():
    assert upload(uuid4(), SAMPLE).status_code == 404
    assert client.get(f"/cases/{uuid4()}/documents").status_code == 404


def test_filename_is_only_a_label(case_id):
    assert upload(case_id, SAMPLE, "../../etc/passwd.pdf").json()["filename"] == "passwd.pdf"
