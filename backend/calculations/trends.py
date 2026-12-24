# How each figure moved over the years (spec 13a). No AI is used.
#
# A statement can show more than one year side by side: "AED  2025  2024  2023".
# For each figure we read every year on its own, keep the years that were read clearly,
# and work out the change from the oldest to the latest year.
#
# How to read this file: start at the bottom.
#   1. case_trends      the trends of every figure of a case
#   2. figure_trend     the trend of one figure
#   3. the small functions above them each do one simple job

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from pdf.figures import FIGURES, PageText, find_all_cells, read_figure_for_year
from pdf.periods import is_established
from validations.results import Figure
from validations.trends import (
    FigureTrend,
    SkippedFigure,
    SkippedYear,
    TrendChange,
    TrendPoint,
)

# We show at most this many years of one figure: the newest ones.
MOST_TREND_YEARS = 5

# The problem of a figure whose years use different currencies (R3).
NOT_COMPARABLE = "Years use different currencies, so they are not compared."

# The problem of one year that cannot be compared with the others (R3, changed after
# the PR 41 review: one interim year no longer hides the full years).
NO_PERIOD = "The period of this year could not be found."
NOT_FULL_YEAR = "Not a full year."


# The trends of a case: the figures with at least two years, and the figures whose
@dataclass
class CaseTrendResult:
    figures: list[FigureTrend] = field(default_factory=list)
    skipped_figures: list[SkippedFigure] = field(default_factory=list)


# Every different year in which a figure appears, newest first, at most 5.
def years_of_figure(name: str, pages: list[PageText]) -> list[int]:
    years = []
    for cell in find_all_cells(name, pages):
        if cell.year is None:
            continue
        if cell.year not in years:
            years.append(cell.year)
    years.sort(reverse=True)
    return years[:MOST_TREND_YEARS]


# True when a period figure covers a full year (R3).
def is_full_year(figure: Figure) -> bool:
    if not is_established(figure.period):
        return False
    if figure.period.measurement == "period":
        return figure.period.frequency == "annual"
    return True


# The year every other year is compared with: the newest found year that is a full
# year, or None when there is none. found is newest first.
def reference_year(found: list[Figure]) -> Figure | None:
    for figure in found:
        if is_full_year(figure):
            return figure
    return None


# Why one found year cannot be compared with the reference year, or None when it can.
# A balance sheet figure must be measured on the same day and month as the reference
# (31 December 2024 and 31 December 2025).
def year_problem(figure: Figure, reference: Figure) -> str | None:
    if not is_established(figure.period):
        return NO_PERIOD
    if not is_full_year(figure):
        return NOT_FULL_YEAR
    if figure.period.measurement == "period":
        return None
    same_day = figure.period.end.day == reference.period.end.day
    same_month = figure.period.end.month == reference.period.end.month
    if same_day and same_month:
        return None
    return f"Not on the same day of the year as {reference.year}."


# True when every kept year uses the same currency (R3).
def same_currency(kept: list[Figure]) -> bool:
    for figure in kept:
        if figure.currency != kept[0].currency:
            return False
    return True


# The year of a skipped entry, for sorting oldest first.
def skipped_year(entry: SkippedYear) -> int:
    return entry.year


# The change from the oldest to the latest amount (R4).
def trend_change(oldest: TrendPoint, latest: TrendPoint) -> TrendChange:
    # The direction compares the amounts before any rounding.
    if latest.amount > oldest.amount:
        direction = "up"
    elif latest.amount < oldest.amount:
        direction = "down"
    else:
        direction = "flat"

    # No percent from 0: it would be endless. A loss uses its size, so a smaller loss is "up".
    percent = None
    if oldest.amount != 0:
        exact = (latest.amount - oldest.amount) / abs(oldest.amount) * 100
        percent = exact.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        # A tiny fall rounds to "-0.0"; show it as "0.0" (the direction still says down).
        if percent == 0:
            percent = Decimal("0.0")

    return TrendChange(
        from_year=oldest.year,
        to_year=latest.year,
        percent=percent,
        direction=direction,
    )


# One found figure as a point of the chart.
def point_of(figure: Figure) -> TrendPoint:
    return TrendPoint(
        year=figure.year,
        amount=figure.amount,
        document_id=figure.document_id,
        filename=figure.filename,
        page_number=figure.page_number,
    )


# The trend of one figure. Gives a FigureTrend, a SkippedFigure, or None when the figure
# shows fewer than two years and nothing needs to be said about it.
def figure_trend(name: str, pages: list[PageText]):
    years = years_of_figure(name, pages)
    # One year only: no trend, and nothing to report.
    if len(years) < 2:
        return None

    # Read each year on its own. found and skipped are newest first.
    found = []
    skipped = []
    for year in years:
        figure = read_figure_for_year(name, pages, year)
        if figure.status == "found":
            found.append(figure)
        elif figure.status == "unclear":
            skipped.append(SkippedYear(year=year, problem=figure.problem))
        # A missing year is left out without a word.

    # Keep the years that can be compared with the reference year; skip the others
    # with their reason (R3).
    reference = reference_year(found)
    kept = []
    for figure in found:
        problem = NO_PERIOD
        if reference is not None:
            problem = year_problem(figure, reference)
        if problem is None:
            kept.append(figure)
        else:
            skipped.append(SkippedYear(year=figure.year, problem=problem))

    # Show the oldest year first.
    kept.reverse()
    skipped.sort(key=skipped_year)

    if len(kept) >= 2:
        if not same_currency(kept):
            not_comparable = [SkippedYear(year=None, problem=NOT_COMPARABLE)]
            return SkippedFigure(name=name, skipped=not_comparable)

        points = []
        for figure in kept:
            points.append(point_of(figure))
        return FigureTrend(
            name=name,
            currency=kept[0].currency,
            points=points,
            change=trend_change(points[0], points[-1]),
            skipped=skipped,
        )

    if len(skipped) > 0:
        return SkippedFigure(name=name, skipped=skipped)
    return None


# The trends of every figure of a case, in the order of FIGURES.
def case_trends(pages: list[PageText]) -> CaseTrendResult:
    result = CaseTrendResult()
    for name in FIGURES:
        trend = figure_trend(name, pages)
        if isinstance(trend, FigureTrend):
            result.figures.append(trend)
        elif isinstance(trend, SkippedFigure):
            result.skipped_figures.append(trend)
    return result
