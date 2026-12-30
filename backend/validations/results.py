# The shape of the results we send back: figures, ratios and warnings.

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


# The financial period a figure belongs to. Empty parts could not be read safely.
class Period(BaseModel):
    # "point_in_time": measured on one day, such as total assets "as at 31 December 2025".
    # "period": added up over some time, such as revenue for the "year ended 31 December 2025".
    measurement: Literal["point_in_time", "period"]
    frequency: Literal["annual", "half_year", "quarterly", "monthly"] | None = None
    financial_year: int | None = None
    # The first day of the period. Empty for point-in-time figures.
    start: date | None = None
    # The last day of the period, or the day of a point-in-time figure.
    end: date | None = None


# One number from the documents, such as revenue, and where it was found.
# If it was not found, amount is empty and problem says why.
class Figure(BaseModel):
    name: str
    status: Literal["found", "missing", "unclear"]
    amount: Decimal | None = None
    currency: str | None = None
    year: int | None = None
    period: Period | None = None
    document_id: UUID | None = None
    filename: str | None = None
    page_number: int | None = None
    problem: str | None = None
    # Set when an analyst entered this figure by hand (spec 17). It then has no document.
    correction: "FigureCorrection | None" = None


# Why a figure was entered by hand, and what the documents say about it.
class FigureCorrection(BaseModel):
    reason: str
    created_at: datetime
    # The figure exactly as it was read from the documents: found, missing or unclear.
    read: Figure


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
    # The figures of this ratio that an analyst entered by hand (spec 17).
    entered_figures: list[str] = []


# What we checked about one uploaded document before using it.
class DocumentCheck(BaseModel):
    document_id: UUID
    filename: str
    document_type: Literal[
        "financial_statement",
        "balance_sheet",
        "debt_schedule",
        "receivables_ageing",
        "credit_policy",
        "analyst_notes",
        "unknown",
    ]
    # The company the document names, if we found one.
    company_found: str | None = None
    # "verified": it names the case's company. "mismatch": it names another company.
    # "unverified": it names no company we can recognise.
    ownership: Literal["verified", "mismatch", "unverified"]
    # Only verified financial documents are used for the ratios.
    use_for_calculations: bool
    # For the questions-and-answers feature that comes later (RAG).
    use_for_questions: Literal["yes", "no", "pending"]
    # Why the document is not used, in one sentence. Empty when it is used.
    problem: str | None = None


# One piece of a bar, such as the interest inside all loan payments.
class ChartPart(BaseModel):
    name: str
    amount: Decimal


# One bar of a chart. The total is the sum of its parts.
class ChartBar(BaseModel):
    name: str
    total: Decimal
    parts: list[ChartPart]


# One chart: a few amounts to compare. Python works out every amount, and the screen
# only turns them into lengths.
class Chart(BaseModel):
    name: str
    question: str
    # The names of the ratios this chart belongs to.
    ratios: list[str]
    currency: str | None = None
    # The period in words, such as "Year ended 31 December 2025".
    period: str | None = None
    bars: list[ChartBar] = []
    # Why there are no bars. Empty when there are bars.
    problem: str | None = None
    # What is left out of a chart that does have bars, and why.
    note: str | None = None


# Everything the results screen needs.
class Analysis(BaseModel):
    documents: list[DocumentCheck] = []
    figures: list[Figure]
    ratios: list[Ratio]
    warnings: list[str]
    charts: list[Chart] = []
    # Documents still "queued" or "processing". Their figures are not included yet.
    # The default 0 lets code that builds an Analysis without it keep working.
    documents_processing: int = 0
    # Documents that "failed". They are left out, and the screen must say so.
    documents_failed: int = 0
