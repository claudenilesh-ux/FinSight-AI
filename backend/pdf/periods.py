# Works out which financial period a figure belongs to. No AI is used.
#
# Why this matters: a quarter's profit divided by a full year's revenue gives a margin
# that looks real but is wrong. So every figure gets a period, and a ratio only uses
# figures whose periods fit together. If we cannot tell the period, we say so.
#
# How to read this file: start at the bottom.
#   1. period_of_cell     gives the period of one amount on one page
#   2. read_page_period   finds the period phrases on a page, such as "Year ended 31 December 2025"
#   3. the small functions above them each do one simple job

import re
from dataclasses import dataclass
from datetime import date, timedelta

from validations.results import Period

# Figures that are measured on one day (a balance sheet), not over a period.
POINT_IN_TIME_FIGURES = {
    "total_current_assets",
    "total_assets",
    "total_current_liabilities",
    "short_term_debt",
    "long_term_debt",
    "total_liabilities",
    "total_equity",
    "trade_receivables",
    "receivables_over_60_days_late",
}

MONTH_NUMBERS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
# Short names: "Dec" and "Sept" (spec 16, R11).
for full_name, number in list(MONTH_NUMBERS.items()):
    MONTH_NUMBERS[full_name[:3]] = number
MONTH_NUMBERS["sept"] = 9

# Every word that can stand in a date.
DATE_WORDS = set(MONTH_NUMBERS) | {"st", "nd", "rd", "th"}

# The words that start a period, and how many months that period lasts.
# The longer phrases come first, so "six months ended" is not read as "month ended".
PERIOD_WORDS = [
    ("twelve months ended", "annual", 12),
    ("12 months ended", "annual", 12),
    ("year ended", "annual", 12),
    ("years ended", "annual", 12),
    ("year ending", "annual", 12),
    ("six months ended", "half_year", 6),
    ("6 months ended", "half_year", 6),
    ("half year ended", "half_year", 6),
    ("half-year ended", "half_year", 6),
    ("half years ended", "half_year", 6),
    ("half-years ended", "half_year", 6),
    ("three months ended", "quarterly", 3),
    ("3 months ended", "quarterly", 3),
    ("quarter ended", "quarterly", 3),
    ("quarter ending", "quarterly", 3),
    ("month ended", "monthly", 1),
]

# A date such as "31 December 2025" or "31 December" (the year may be missing).
DATE = r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\.?,?(?:\s+(20\d\d))?"
# "as at 31 December 2025" or "as of 31 December 2025": the day of a balance sheet.
AS_AT = re.compile(r"\bas (?:at|of) " + DATE)
# A line that is only "At 31 December 2025" (spec 16, R11).
AT_LINE = re.compile(r"^\s*at " + DATE + r"\s*$", re.MULTILINE)
# "Q1 2025" or "Q3 FY2025": a quarter without an exact date.
QUARTER = re.compile(r"\bq[1-4]\s*(?:fy\s*)?(20\d\d)\b")


# The period phrases found on one page. Anything we could not find is None.
@dataclass
class PagePeriod:
    frequency: str | None = None  # "annual", "half_year", "quarterly" or "monthly"
    months: int | None = None
    end_day: int | None = None
    end_month: int | None = None
    end_year: int | None = None
    as_at_day: int | None = None
    as_at_month: int | None = None
    as_at_year: int | None = None
    # True when the page names two different kinds of period, so we cannot choose one.
    unclear: bool = False


# Turn day, month and year into a date. None if any part is missing or impossible.
def make_date(day: int | None, month: int | None, year: int | None) -> date | None:
    if day is None or month is None or year is None:
        return None
    try:
        return date(year, month, day)
    except ValueError:  # For example 31 February.
        return None


# The first day of a period that lasts some months and ends on the given day.
# A year ended 31 December 2025 starts on 1 January 2025.
def start_of_period(end: date, months: int) -> date:
    next_day = end + timedelta(days=1)
    month = next_day.month - months
    year = next_day.year
    while month < 1:
        month = month + 12
        year = year - 1
    start = make_date(next_day.day, month, year)
    if start is None:
        # That day does not exist, for example 29 February 2023. This happens when a period
        # ends just before the end of a month. Start on the first day of the next month.
        start = date(year, month + 1, 1)
    return start


# Read the day, month and year of a match of the DATE pattern.
def read_date_parts(match: re.Match, first_group: int) -> tuple[int, int, int | None] | None:
    day = int(match.group(first_group))
    month = MONTH_NUMBERS.get(match.group(first_group + 1))
    if month is None:
        return None
    year_text = match.group(first_group + 2)
    year = None
    if year_text is not None:
        year = int(year_text)
    return day, month, year


# Find the period phrases on one page.
def read_page_period(page_text: str) -> PagePeriod:
    text = page_text.lower()
    found = PagePeriod()
    kinds = set()

    # "Year ended 31 December 2025" and similar phrases.
    for words, frequency, months in PERIOD_WORDS:
        pattern = re.compile(r"\b" + re.escape(words) + r"\s+" + DATE)
        for match in pattern.finditer(text):
            # Skip "six months ended" when we are looking for "month ended".
            before = text[: match.start()]
            if words == "month ended" and re.search(r"(six|three|twelve|\d+)\s$", before):
                continue
            parts = read_date_parts(match, 1)
            if parts is None:
                continue
            kinds.add(frequency)
            if found.frequency is None:
                found.frequency = frequency
                found.months = months
                found.end_day, found.end_month, found.end_year = parts

    # "Q1 2025": a quarter, but we do not know its exact dates.
    for match in QUARTER.finditer(text):
        kinds.add("quarterly")
        if found.frequency is None:
            found.frequency = "quarterly"
            found.months = 3
            found.end_year = int(match.group(1))

    # "As at 31 December 2025": the day of the balance sheet.
    as_at_match = AS_AT.search(text)
    if as_at_match:
        parts = read_date_parts(as_at_match, 1)
        if parts is not None:
            found.as_at_day, found.as_at_month, found.as_at_year = parts
    else:
        # Lines such as "At 31 December 2025", only when they all name the same day.
        days = set()
        for match in AT_LINE.finditer(text):
            days.add(read_date_parts(match, 1))
        if len(days) == 1 and None not in days:
            found.as_at_day, found.as_at_month, found.as_at_year = days.pop()

    # A page that names a quarter and a year (for example) cannot tell us which one an
    # amount belongs to.
    if len(kinds) > 1:
        found.unclear = True
    return found


# The period of one amount.
#   name          the figure, such as "revenue"
#   page_period   what read_page_period found on its page
#   year          the year of the amount's column or row, if there is one
#   fy_label      True when that column or row was written as "FY 2025"
def period_of_cell(name: str, page_period: PagePeriod, year: int | None, fy_label: bool) -> Period:
    if name in POINT_IN_TIME_FIGURES:
        measurement = "point_in_time"
    else:
        measurement = "period"

    if page_period.unclear:
        return Period(measurement=measurement)

    # Step 1: how often is it reported? "FY 2025" always means a full year.
    frequency = page_period.frequency
    months = page_period.months
    if fy_label:
        if frequency is not None and frequency != "annual":
            # The column says a year, but the page says another period.
            return Period(measurement=measurement)
        frequency = "annual"
        months = 12

    # Step 2: which year? The column's year wins over the year in the page's phrase.
    column_year = year
    if year is None:
        year = page_period.end_year

    # Step 3: the end date of the period, and its first day.
    end = make_date(page_period.end_day, page_period.end_month, year)
    start = None
    if end is not None and months is not None:
        start = start_of_period(end, months)

    financial_year = year
    if financial_year is None and end is not None:
        financial_year = end.year

    # Step 4: a balance sheet figure is measured on one day: "as at", or the period's end.
    if measurement == "point_in_time":
        # A comparative column, such as 2024, has its own year.
        as_at_year = column_year
        if as_at_year is None:
            as_at_year = page_period.as_at_year
        as_at = make_date(page_period.as_at_day, page_period.as_at_month, as_at_year)
        if as_at is None:
            as_at = end
        if as_at is not None and financial_year is None:
            financial_year = as_at.year
        return Period(
            measurement=measurement,
            frequency=frequency,
            financial_year=financial_year,
            end=as_at,
        )

    return Period(
        measurement=measurement,
        frequency=frequency,
        financial_year=financial_year,
        start=start,
        end=end,
    )


# Is this period known well enough to use in a ratio?
def is_established(period: Period | None) -> bool:
    if period is None:
        return False
    if period.measurement == "point_in_time":
        return period.end is not None
    # A period needs to say how long it is, and when it ends or which year it is.
    if period.frequency is None:
        return False
    return period.end is not None or period.financial_year is not None


# Explain why two periods do not fit together, or return None if they do.
def why_periods_differ(first: Period, second: Period) -> str | None:
    both_periods = first.measurement == "period" and second.measurement == "period"
    if both_periods and first.frequency != second.frequency:
        return "different reporting periods"
    if first.end is not None and second.end is not None and first.end != second.end:
        return "different dates"
    if first.start is not None and second.start is not None and first.start != second.start:
        return "different dates"
    if first.financial_year != second.financial_year:
        return "different years"
    return None
