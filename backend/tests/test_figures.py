# Tests for reading one figure for any year (spec 13a, R1).
# The other tests of read_figure (in test_analysis.py and others) must pass unchanged.

from datetime import date
from decimal import Decimal
from uuid import uuid4

from pdf.figures import PageText, read_figure, read_figure_for_year

THREE_YEARS = (
    "Year ended 31 December 2025\n"
    "AED   2025   2024   2023\n"
    "Revenue   4,200,000   3,800,000   3,200,000"
)

# A page whose amounts have no year: it names no year at all.
NO_YEAR = "AED\nRevenue 100"


def pages_of(*texts: str) -> list[PageText]:
    document_id = uuid4()
    pages = []
    for number, text in enumerate(texts, start=1):
        pages.append(PageText(document_id, "a.pdf", number, text))
    return pages


def test_an_older_year_is_read_with_its_own_period():
    figure = read_figure_for_year("revenue", pages_of(THREE_YEARS), 2023)
    assert figure.status == "found"
    assert figure.amount == Decimal("3200000")
    assert figure.year == 2023
    assert figure.period.frequency == "annual"
    assert figure.period.end == date(2023, 12, 31)
    assert (figure.filename, figure.page_number) == ("a.pdf", 1)


def test_read_figure_still_gives_the_latest_year():
    figure = read_figure("revenue", pages_of(THREE_YEARS))
    assert (figure.status, figure.amount, figure.year) == ("found", Decimal("4200000"), 2025)
    assert figure.period.end == date(2025, 12, 31)
    # Asking for the latest year gives the same answer.
    assert read_figure_for_year("revenue", pages_of(THREE_YEARS), 2025).amount == figure.amount


def test_a_year_that_is_not_shown_is_missing():
    figure = read_figure_for_year("revenue", pages_of(THREE_YEARS), 2022)
    assert (figure.status, figure.problem) == ("missing", "Not found for 2022.")
    assert figure.amount is None


def test_a_figure_that_is_nowhere_is_not_found_in_the_documents():
    figure = read_figure_for_year("total_equity", pages_of(THREE_YEARS), 2023)
    assert (figure.status, figure.problem) == ("missing", "Not found in the documents.")


def test_places_without_a_year_belong_only_to_the_latest_year():
    pages = pages_of(NO_YEAR)
    figure = read_figure("revenue", pages)
    assert (figure.status, figure.amount, figure.year) == ("found", Decimal("100"), None)
    # The latest year is None here, so asking for None gives the same figure.
    assert read_figure_for_year("revenue", pages, None) == figure
    older = read_figure_for_year("revenue", pages, 2023)
    assert (older.status, older.problem) == ("missing", "Not found for 2023.")


def test_a_place_without_a_year_still_shows_a_conflict_in_the_latest_year():
    # A one-year page in 2025 and a page without a year that says something else.
    pages = pages_of(THREE_YEARS, NO_YEAR)
    latest = read_figure("revenue", pages)
    assert latest.status == "unclear"
    assert latest.problem == "Different amounts in a.pdf page 1, a.pdf page 2."
    # An older year does not use the page without a year.
    older = read_figure_for_year("revenue", pages, 2024)
    assert (older.status, older.amount) == ("found", Decimal("3800000"))
