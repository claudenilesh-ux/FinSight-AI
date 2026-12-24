# The shape of one audit event as the API sends it back (spec 02b, R6).

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AuditEvent(BaseModel):
    """One action on a case: what was done, when, by whom, and about what."""

    # Unknown fields are refused.
    model_config = ConfigDict(extra="forbid")

    id: UUID
    # The order of the events: a higher seq happened later.
    seq: int
    happened_at: datetime
    # Always "analyst": there is no login.
    actor: str
    action: str
    # The case, document, run or memo the action was about.
    subject_id: UUID | None
    # A short note, such as a file name or "current_ratio: ok".
    detail: str | None
