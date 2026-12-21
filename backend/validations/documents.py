# The shape of the document data we send back.

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


# What the API tells the client about an uploaded PDF. The file itself is not included.
class Document(BaseModel):
    id: UUID
    case_id: UUID
    filename: str
    size_bytes: int
    page_count: int
    pages_without_text: list[int]
    uploaded_at: datetime


# The text of one page.
class Page(BaseModel):
    page_number: int
    text: str
