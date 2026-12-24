# Tests for the trends of a case: every year of every figure (spec 13a, R2 to R4).
# The pages are written by hand, so each rule is checked on its own.

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from calculations.trends import (
    MOST_TREND_YEARS,
    NO_PERIOD,
    NOT_COMPARABLE,
    NOT_FULL_YEAR,
    case_trends,
    trend_change,
)
from pdf.figures import PageText
from pdf.reader import extract_pages
from validations.trends import TrendPoint

SAMPLES = Path(__file__).parents[2] / "samples"

# A full year, so each year column gets a clear annual period.
YEAR_2025 = "Year ended 31 December 2025\n"


# Each text is one page of its own file: a.pdf, b.pdf and so on.
def pages_of(*texts: str) -> list[PageText]:
    pages = []
    for index, text in enumerate(texts):
        filename = "abcdefgh"[index] + ".pdf"
        pages.append(PageText(uuid4(), filename, 1, text))
    return pages


def trends_by_name(pages: list[PageText]) -> dict:
    found = {}
    for trend in case_trends(pages).figures:
        found[trend.name] = trend
    return found


def skipped_by_name(pages: list[PageText]) -> dict:
    found = {}
    for skipped in case_trends(pages).skipped_figures:
        found[skipped.name] = skipped.skipped
    return found


def amounts_of(trend) -> list[tuple[int, str]]:
    amounts = []
    for point in trend.points:
        amounts.append((point.year, str(point.amount)))
    return amounts


# ---------- R2: which years and which figures ----------


def test_three_years_give_points_oldest_first_and_figures_in_order():
    page = (
        YEAR_2025 + "AED   2025   2024   2023\n"
        "Revenue   4,200,000   3,800,000   3,200,000\n"
        "Profit for the year   560,000   445,000   250,000"
    )
    result = case_trends(pages_of(page))
    names = []
    for trend in result.figures:
        names.append(trend.name)
    assert names == ["revenue", "net_profit"]
    assert result.skipped_figures == []
    revenue = result.figures[0]
    assert revenue.currency == "AED"
    assert amounts_of(revenue) == [(2023, "3200000"), (2024, "3800000"), (2025, "4200000")]
    assert (revenue.change.from_year, revenue.change.to_year) == (2023, 2025)
    assert (str(revenue.change.percent), revenue.change.direction) == ("31.3", "up")
    assert revenue.skipped == []
    point = revenue.points[0]
    assert (point.filename, point.page_number) == ("a.pdf", 1)


def test_the_four_al_noor_samples_give_no_trend():
    pages = []
    for path in sorted(SAMPLES.glob("[1-4]-*.pdf")):
        for number, text in enumerate(extract_pages(path.read_bytes()), start=1):
            pages.append(PageText(uuid4(), path.name, number, text))
    assert len(pages) == 4
    result = case_trends(pages)
    assert (result.figures, result.skipped_figures) == ([], [])


def test_a_one_year_page_without_a_period_gives_no_trend():
    result = case_trends(pages_of("AED\nRevenue 100\nTotal equity 50"))
    assert (result.figures, result.skipped_figures) == ([], [])


def test_an_unclear_year_is_skipped_with_its_problem():
    three_years = YEAR_2025 + "AED   2025   2024   2023\nRevenue   400   380   320"
    other_2024 = "Year ended 31 December 2024\nAED\nRevenue 999"
    revenue = trends_by_name(pages_of(three_years, other_2024))["revenue"]
    assert amounts_of(revenue) == [(2023, "320"), (2025, "400")]
    assert len(revenue.skipped) == 1
    assert revenue.skipped[0].year == 2024
    assert revenue.skipped[0].problem == "Different amounts in a.pdf page 1, b.pdf page 1."
    assert (revenue.change.from_year, str(revenue.change.percent)) == (2023, "25.0")


def test_two_unclear_years_are_listed_oldest_first():
    four_years = YEAR_2025 + "AED   2025   2024   2023   2022\nRevenue   400   380   320   300"
    other_2024 = "Year ended 31 December 2024\nAED\nRevenue 999"
    other_2023 = "Year ended 31 December 2023\nAED\nRevenue 888"
    revenue = trends_by_name(pages_of(four_years, other_2024, other_2023))["revenue"]
    years = []
    for skipped in revenue.skipped:
        years.append(skipped.year)
    assert years == [2023, 2024]


def test_one_clear_year_and_an_unclear_year_go_to_skipped_figures():
    two_years = YEAR_2025 + "AED   2025   2024\nRevenue   400   380"
    other_2024 = "Year ended 31 December 2024\nAED\nRevenue 999"
    result = case_trends(pages_of(two_years, other_2024))
    assert result.figures == []
    assert len(result.skipped_figures) == 1
    skipped = result.skipped_figures[0]
    assert skipped.name == "revenue"
    assert len(skipped.skipped) == 1
    assert skipped.skipped[0].year == 2024
    assert skipped.skipped[0].problem == "Different amounts in a.pdf page 1, b.pdf page 1."


def test_a_year_without_a_clear_amount_is_skipped():
    # Two amounts under three years: the row is unclear for every year of that page.
    three_years = YEAR_2025 + "AED   2025   2024   2023\nRevenue   400   380"
    result = case_trends(pages_of(three_years))
    assert result.figures == []
    # No year was read, and the cells have no year: nothing to show.
    assert result.skipped_figures == []


def test_a_missing_year_is_left_out_without_a_word():
    # 2024 has a column on the balance sheet page, but no revenue row there.
    profit = YEAR_2025 + "AED   2025   2023\nRevenue   400   320"
    balance = "As at 31 December 2025\nAED   2025   2024\nTotal equity   90   80"
    revenue = trends_by_name(pages_of(profit, balance))["revenue"]
    assert amounts_of(revenue) == [(2023, "320"), (2025, "400")]
    assert revenue.skipped == []


def test_only_the_five_newest_years_are_used():
    page = (
        YEAR_2025 + "AED   2025   2024   2023   2022   2021   2020\n"
        "Revenue   600   500   400   300   200   100"
    )
    revenue = trends_by_name(pages_of(page))["revenue"]
    years = []
    for point in revenue.points:
        years.append(point.year)
    assert MOST_TREND_YEARS == 5
    assert years == [2021, 2022, 2023, 2024, 2025]


def test_a_negative_amount_is_a_negative_point():
    page = YEAR_2025 + "AED   2025   2024\nProfit for the year   50,000   (120,000)"
    net_profit = trends_by_name(pages_of(page))["net_profit"]
    assert amounts_of(net_profit) == [(2024, "-120000"), (2025, "50000")]
    assert net_profit.change.direction == "up"


def test_thousands_are_multiplied():
    page = YEAR_2025 + "AED 000   2025   2024\nRevenue   420   380"
    revenue = trends_by_name(pages_of(page))["revenue"]
    assert amounts_of(revenue) == [(2024, "380000"), (2025, "420000")]


# ---------- R3: the same currency and full years ----------


def assert_not_comparable(pages: list[PageText], name: str) -> None:
    result = case_trends(pages)
    for trend in result.figures:
        assert trend.name != name
    skipped = skipped_by_name(pages)[name]
    assert len(skipped) == 1
    assert (skipped[0].year, skipped[0].problem) == (None, NOT_COMPARABLE)


def test_two_currencies_are_not_compared():
    dirhams = YEAR_2025 + "AED\nRevenue 100"
    dollars = "Year ended 31 December 2024\nUSD\nRevenue 90"
    assert_not_comparable(pages_of(dirhams, dollars), "revenue")


# Changed after the PR 41 review: a year that cannot be compared is skipped on its own,
# with its reason, and the other years still make a trend.
def skipped_years_of(pages: list[PageText], name: str) -> list[tuple]:
    for trend in case_trends(pages).figures:
        assert trend.name != name
    entries = []
    for entry in skipped_by_name(pages)[name]:
        entries.append((entry.year, entry.problem))
    return entries


def test_a_quarter_is_skipped_and_one_year_is_left():
    quarter = "Three months ended 31 March 2025\nAED\nRevenue 100"
    year = "Year ended 31 December 2024\nAED\nRevenue 90"
    assert skipped_years_of(pages_of(quarter, year), "revenue") == [(2025, NOT_FULL_YEAR)]


def test_years_without_a_period_are_skipped():
    page = "AED   2025   2024\nRevenue   100   90"
    assert skipped_years_of(pages_of(page), "revenue") == [(2024, NO_PERIOD), (2025, NO_PERIOD)]


def test_an_unclear_year_and_years_without_a_period_are_each_listed_oldest_first():
    three_years = "AED   2025   2024   2023\nRevenue   400   380   320"
    other_2024 = "AED\n2024\nRevenue 999"
    entries = skipped_years_of(pages_of(three_years, other_2024), "revenue")
    assert entries[0] == (2023, NO_PERIOD)
    assert entries[1][0] == 2024
    assert entries[1][1].startswith("Different amounts")
    assert entries[2] == (2025, NO_PERIOD)


# The review's case: a newer interim statement must not hide three full years.
def test_a_newer_quarter_does_not_hide_the_full_years():
    three_years = YEAR_2025 + "AED   2025   2024   2023\nRevenue   400   380   320"
    quarter = "Three months ended 31 March 2026\nAED\nRevenue 120"
    pages = pages_of(three_years, quarter)
    revenue = trends_by_name(pages)["revenue"]
    assert amounts_of(revenue) == [(2023, "320"), (2024, "380"), (2025, "400")]
    skipped = []
    for entry in revenue.skipped:
        skipped.append((entry.year, entry.problem))
    assert skipped == [(2026, NOT_FULL_YEAR)]


def test_a_balance_sheet_with_two_year_ends_is_a_trend():
    page = "As at 31 December 2025\nAED   2025   2024\nTotal equity   1,000,000   900,000"
    total_equity = trends_by_name(pages_of(page))["total_equity"]
    assert amounts_of(total_equity) == [(2024, "900000"), (2025, "1000000")]
    assert str(total_equity.change.percent) == "11.1"


def test_a_balance_sheet_on_another_day_is_skipped():
    june = "As at 30 June 2025\nAED\nTotal equity 100"
    december = "As at 31 December 2024\nAED\nTotal equity 90"
    expected = [(2024, "Not on the same day of the year as 2025.")]
    assert skipped_years_of(pages_of(june, december), "total_equity") == expected


# ---------- R4: the change ----------


def point(year: int, amount: str) -> TrendPoint:
    return TrendPoint(
        year=year,
        amount=Decimal(amount),
        document_id=uuid4(),
        filename="a.pdf",
        page_number=1,
    )


@pytest.mark.parametrize(
    "oldest, latest, percent, direction",
    [
        ("3200000", "4200000", "31.3", "up"),  # 31.25 exactly: half up matters
        ("4200000", "3200000", "-23.8", "down"),
        ("0", "5", None, "up"),
        ("0", "-5", None, "down"),
        ("0", "0", None, "flat"),
        ("-100", "-50", "50.0", "up"),  # a smaller loss is up
        ("-100", "-150", "-50.0", "down"),
        ("1000000", "1000000", "0.0", "flat"),
        ("1000000", "1000100", "0.0", "up"),  # the direction uses the exact amounts
        ("1000000", "999900", "0.0", "down"),
    ],
)
def test_change_from_the_oldest_to_the_latest(oldest, latest, percent, direction):
    change = trend_change(point(2023, oldest), point(2025, latest))
    assert (change.from_year, change.to_year) == (2023, 2025)
    assert change.direction == direction
    if percent is None:
        assert change.percent is None
    else:
        assert str(change.percent) == percent


def test_the_percent_is_a_string_in_json():
    change = trend_change(point(2023, "3200000"), point(2025, "4200000"))
    assert change.model_dump(mode="json")["percent"] == "31.3"
    flat = trend_change(point(2023, "7"), point(2025, "7"))
    assert flat.model_dump(mode="json")["percent"] == "0.0"
