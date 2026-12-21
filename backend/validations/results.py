# The shape of the results we send back: figures, ratios and warnings.

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


# One number from the documents, such as revenue, and where it was found.
# If it was not found, amount is empty and problem says why.
class Figure(BaseModel):
    name: str
    status: Literal["found", "missing", "unclear"]
    amount: Decimal | None = None
    currency: str | None = None
    year: int | None = None
    document_id: UUID | None = None
    filename: str | None = None
    page_number: int | None = None
    problem: str | None = None


# One calculated result, such as the current ratio, and how it compares with its limit.
class Ratio(BaseModel):
    name: str
    question: str
    formula: str
    unit: Literal["times", "percent"]
    value: Decimal | None = None
    problem: str | None = None
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    # None means "not checked": there is no limit, or no value to compare with it.
    needs_review: bool | None = None


# Everything the results screen needs.
class Analysis(BaseModel):
    figures: list[Figure]
    ratios: list[Ratio]
    warnings: list[str]
