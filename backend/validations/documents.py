# The shape of the document data we send back.

from datetime import datetime
from uuid import UUID

from typing import Literal

from pydantic import BaseModel


# What the API tells the client about an uploaded PDF. The file itself is not included.
class Document(BaseModel):
    id: UUID
    case_id: UUID
    filename: str
    size_bytes: int
    # Empty until the background job has read the pages.
    page_count: int | None
    pages_without_text: list[int]
    # Pages whose hidden text was removed (spec 10b, R6). Needs review.
    pages_with_hidden_text: list[int]
    # Scanned pages read by OCR (spec 03a, R10). Needs review: OCR can misread a digit.
    pages_read_by_ocr: list[int]
    # Pages that look scanned but were not read (skipped, OCR unavailable, too large).
    pages_without_ocr: list[int]
    uploaded_at: datetime
    # "queued" and "processing" mean the pages are not read yet.
    status: Literal["queued", "processing", "ready", "failed"]
    # Why processing failed. Empty unless status is "failed".
    error: str | None
    # When the pages were saved. Empty until status is "ready".
    processed_at: datetime | None
    # How many times the worker has started reading this file.
    tries: int
    # Search index (spec 05). "waiting" and "indexing" mean the chunks are not saved yet.
    # Ratios never wait for this.
    search_status: Literal["waiting", "indexing", "indexed", "failed"]
    # Why indexing failed. Empty unless search_status is "failed".
    search_error: str | None
    # How many chunks were saved. Empty until the document is indexed.
    chunk_count: int | None


# The text of one page.
class Page(BaseModel):
    page_number: int
    text: str
