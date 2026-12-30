# Puts the figures that an analyst entered by hand in place of the ones read from the
# documents (spec 17). No AI is used.
#
# How to read this file: start at the bottom.
#   1. apply_corrections   replaces the figures of one case
#   2. corrected_figure    makes one figure from what the analyst entered
#   3. the small functions above them each do one simple job

from datetime import date

from pdf.periods import POINT_IN_TIME_FIGURES, start_of_period
from validations.results import Figure, FigureCorrection, Period


# A balance sheet figure is measured on one day. Every other figure is entered for the
# full year that ends on that day.
def entered_period(name: str, period_end: date) -> Period:
    if name in POINT_IN_TIME_FIGURES:
        return Period(
            measurement="point_in_time", financial_year=period_end.year, end=period_end
        )
    return Period(
        measurement="period",
        frequency="annual",
        financial_year=period_end.year,
        start=start_of_period(period_end, 12),
        end=period_end,
    )


# One figure as the analyst entered it. It has no document and no page, so nothing can
# show it as if it was read from one. What was read is kept inside the correction.
#   entered  a row of the figure_corrections table
#   read     the same figure, as the documents gave it
def corrected_figure(entered, read: Figure) -> Figure:
    return Figure(
        name=read.name,
        status="found",
        amount=entered.amount,
        currency=entered.currency,
        year=entered.period_end.year,
        period=entered_period(read.name, entered.period_end),
        correction=FigureCorrection(
            reason=entered.reason, created_at=entered.created_at, read=read
        ),
    )


# "short_term_debt" and "principal_due" become "short term debt, principal due".
def names_in_words(names: list[str]) -> str:
    words = []
    for name in names:
        words.append(name.replace("_", " "))
    return ", ".join(words)


# The names of the figures that were entered by hand, in the order they are given.
def entered_names(figures: list[Figure]) -> list[str]:
    names = []
    for figure in figures:
        if figure.correction is not None:
            names.append(figure.name)
    return names


# The sentence every screen, answer and memo uses. None when nothing was entered by hand.
def entered_sentence(figures: list[Figure]) -> str | None:
    names = entered_names(figures)
    if len(names) == 0:
        return None
    return f"Entered by the analyst, not read from the documents: {names_in_words(names)}."


# Replace the figures that have a correction. Figures are stored by their name.
def apply_corrections(figures: dict[str, Figure], corrections: list) -> None:
    for entered in corrections:
        read = figures[entered.figure_name]
        figures[entered.figure_name] = corrected_figure(entered, read)
