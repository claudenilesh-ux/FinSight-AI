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

# The problem of a figure whose years cannot be compared (R3).
NOT_COMPARABLE = "Years use different currencies or periods, or are not full years."


# The trends of a case: the figures with at least two years, and the figures whose
# years could not be drawn.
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


# True when the found years of one figure can be compared (R3): the same currency,
# clear periods, full years, and balance sheet days on the same day of the year.
def years_are_comparable(found: list[Figure]) -> bool:
    # found is newest first, so the first one is the latest year.
    latest = found[0]
    for figure in found:
        if figure.currency != latest.currency:
            return False
        if not is_established(figure.period):
            return False
        if not same_kind_of_period(figure, latest):
            return False
    return True


# A period figure must cover a full year. A balance sheet figure must be measured on
# the same day and month as the latest one (31 December 2024 and 31 December 2025).
def same_kind_of_period(figure: Figure, latest: Figure) -> bool:
    period = figure.period
    if period.measurement == "period":
        return period.frequency == "annual"
    if latest.period.end is None:
        return False
    if period.end.day != latest.period.end.day:
        return False
    return period.end.month == latest.period.end.month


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

    # Show the oldest year first.
    found.reverse()
    skipped.reverse()

    if len(found) >= 2:
        # found is oldest first now; the check wants the latest first.
        newest_first = list(reversed(found))
        if not years_are_comparable(newest_first):
            not_comparable = [SkippedYear(year=None, problem=NOT_COMPARABLE)]
            return SkippedFigure(name=name, skipped=not_comparable)

        points = []
        for figure in found:
            points.append(point_of(figure))
        return FigureTrend(
            name=name,
            currency=found[0].currency,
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
