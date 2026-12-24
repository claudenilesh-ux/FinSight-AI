# The shape of the trends we send back: how each figure moved over the years (spec 13a).
# Python reads every amount and works out every change; the screen only draws them.

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


# One year of one figure, and the page it was read from.
class TrendPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int
    # After the unit multiplier ("AED 000"), sent as a string such as "3200000".
    amount: Decimal
    document_id: UUID
    filename: str
    page_number: int


# The change from the oldest to the latest year.
class TrendChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_year: int
    to_year: int
    # Rounded to one decimal, such as "31.3". Empty when the oldest amount is 0.
    percent: Decimal | None = None
    direction: Literal["up", "down", "flat"]


# A year that is not drawn, and why. year is empty when the problem is about all years.
class SkippedYear(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int | None = None
    problem: str


# One figure with at least two years, oldest year first.
class FigureTrend(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    currency: str
    points: list[TrendPoint]
    change: TrendChange
    skipped: list[SkippedYear] = []


# A figure that shows more than one year, but fewer than two can be drawn.
class SkippedFigure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    skipped: list[SkippedYear]


# Everything the "Over the years" block needs.
class CaseTrends(BaseModel):
    model_config = ConfigDict(extra="forbid")

    figures: list[FigureTrend] = []
    skipped_figures: list[SkippedFigure] = []
    # Documents still being read, or that failed: their years are not included.
    documents_processing: int = 0
    documents_failed: int = 0
