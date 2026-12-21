import hashlib
from datetime import datetime
from pathlib import PurePath
from threading import Lock
from uuid import UUID

import pymupdf
from fastapi import APIRouter, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from analysis import Analysis, analyse
from db import CaseRow, DbSession, DocumentRow, PageRow

# For the whole request. FastAPI stops reading and answers 413 once it is passed.
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PAGES = 200

router = APIRouter(prefix="/cases/{case_id}/documents", tags=["documents"])

# ponytail: PyMuPDF is not thread-safe and FastAPI runs these functions in threads, so
# files are read one at a time. Move to a worker process if uploads start to queue.
pdf_lock = Lock()


class Document(BaseModel):
    id: UUID
    case_id: UUID
    filename: str
    size_bytes: int
    page_count: int
    pages_without_text: list[int]
    uploaded_at: datetime


class Page(BaseModel):
    page_number: int
    text: str


def storable(value: str) -> str:
    """PostgreSQL text cannot hold NUL characters or broken Unicode."""
    return value.replace("\x00", "").encode("utf-8", "replace").decode()


def extract_pages(content: bytes) -> list[str]:
    """Return the text of each page, or raise ValueError with a message for the user."""
    if not content.startswith(b"%PDF-"):
        raise ValueError("The file is not a PDF.")
    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ValueError("The PDF is password protected.")
                if not 1 <= pdf.page_count <= MAX_PAGES:
                    raise ValueError(f"The PDF must have 1 to {MAX_PAGES} pages.")
                return [storable(page.get_text(sort=True)).strip() for page in pdf]
        except (pymupdf.FileDataError, pymupdf.mupdf.FzErrorBase) as error:
            raise ValueError("The PDF is damaged and cannot be read.") from error


def require_case(session: DbSession, case_id: UUID) -> None:
    if session.get(CaseRow, case_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")


def find_document(session: DbSession, case_id: UUID, document_id: UUID) -> DocumentRow:
    document = session.get(DocumentRow, document_id)
    # A document id from another case must look exactly like one that does not exist.
    if document is None or document.case_id != case_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    return document


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=Document,
    max_body_size=MAX_UPLOAD_BYTES,
)
def upload_document(case_id: UUID, file: UploadFile, session: DbSession) -> DocumentRow:
    require_case(session, case_id)
    content = file.file.read()
    try:
        pages = extract_pages(content)
    except ValueError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error

    document = DocumentRow(
        case_id=case_id,
        # Used only as a label, never as a path on disk.
        filename=storable(PurePath(file.filename or "").name)[:255] or "document.pdf",
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        page_count=len(pages),
        pages_without_text=[n for n, text in enumerate(pages, start=1) if not text],
        content=content,
        pages=[PageRow(page_number=n, text=text) for n, text in enumerate(pages, start=1)],
    )
    session.add(document)
    try:
        session.commit()
    except IntegrityError as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="This file is already attached to the case."
        ) from error
    return document


@router.get("", response_model=list[Document])
def list_documents(case_id: UUID, session: DbSession) -> list[DocumentRow]:
    require_case(session, case_id)
    in_case = select(DocumentRow).where(DocumentRow.case_id == case_id)
    return list(session.scalars(in_case.order_by(DocumentRow.uploaded_at, DocumentRow.id)))


@router.get("/{document_id}/pages", response_model=list[Page])
def list_pages(case_id: UUID, document_id: UUID, session: DbSession) -> list[PageRow]:
    return find_document(session, case_id, document_id).pages


@router.get("/{document_id}/analysis")
def analyse_document(case_id: UUID, document_id: UUID, session: DbSession) -> Analysis:
    # Worked out from the stored text on every request, so it can never be out of date.
    return analyse(find_document(session, case_id, document_id).pages)
