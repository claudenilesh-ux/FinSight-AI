# The shape of the answer to "explain this ratio".

from typing import Literal
from uuid import UUID

from pydantic import BaseModel


# A page that a figure of the ratio came from.
class Source(BaseModel):
    document_id: UUID
    filename: str
    page_number: int


class Explanation(BaseModel):
    ratio: str
    # "ok": the text is ready. "withheld": the text had a number that is not in the
    # results, so it is not shown. "unavailable": the model could not give an answer.
    status: Literal["ok", "withheld", "unavailable"]
    # The text, only when the status is "ok".
    explanation: str | None = None
    # Why there is no text, in one sentence. Empty when the status is "ok".
    reason: str | None = None
    sources: list[Source]
    model: str
    prompt_version: str
