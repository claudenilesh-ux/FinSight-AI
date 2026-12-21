# The rules for creating a case, and the shape of a case we send back.

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# A Pydantic model describes the shape of some data and checks it for us.
# If the client sends wrong data, FastAPI answers with error 422 automatically.
class CaseCreate(BaseModel):
    """What the client sends to open a credit review case."""

    model_config = ConfigDict(
        # Reject unknown fields, so a client cannot set a value such as status.
        extra="forbid",
        # Remove spaces at the start and the end of text.
        str_strip_whitespace=True,
    )

    # Field() holds the rules for one value:
    #   gt = greater than, ge = greater or equal, le = less or equal.
    company_name: str = Field(min_length=1, max_length=200)
    # Decimal, not float: money must stay exact.
    requested_amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    # Only these two values are allowed.
    currency: Literal["AED", "USD"]
    # How long the new loan runs, and its interest in percent per year.
    loan_months: int = Field(ge=1, le=360)
    interest_rate: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)


# Case has everything CaseCreate has, plus an id, a status and the creation time.
class Case(CaseCreate):
    """What the API returns: the client's fields plus the ones the server sets."""

    # Older cases were saved without these two, so here they may be empty.
    loan_months: int | None
    interest_rate: Decimal | None
    id: UUID
    status: Literal["draft"]
    created_at: datetime
