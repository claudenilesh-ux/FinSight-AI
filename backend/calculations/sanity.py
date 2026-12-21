# Checks that the figures make sense together, before any ratio uses them. No AI is used.
#
# Some figures can never be true at the same time. For example, more receivables cannot
# be overdue than the company is owed in total. When that happens, the documents (or our
# reading of them) are wrong, so the ratios that use these figures are not calculated.

from dataclasses import dataclass

from pdf.periods import why_periods_differ
from validations.results import Figure


# One figure that broke a rule, and the sentence that explains it.
@dataclass
class Inconsistency:
    figures: list[str]  # The names of the figures involved.
    problem: str


# True if we can compare these figures: all found, in one currency and for one period.
def can_compare(figures: list[Figure]) -> bool:
    for figure in figures:
        if figure.status != "found":
            return False
    first = figures[0]
    for figure in figures[1:]:
        if figure.currency != first.currency:
            return False
        if first.period is None or figure.period is None:
            return False
        if why_periods_differ(first.period, figure.period) is not None:
            return False
    return True


# A figure that can never be below zero.
def check_not_negative(figures: dict[str, Figure], name: str, label: str) -> list[Inconsistency]:
    figure = figures[name]
    if figure.status == "found" and figure.amount < 0:
        return [Inconsistency([name], f"{label} cannot be negative.")]
    return []


# A part that can never be larger than its whole.
def check_part_of_whole(
    figures: dict[str, Figure], part: str, whole: str, sentence: str
) -> list[Inconsistency]:
    if not can_compare([figures[part], figures[whole]]):
        return []
    if figures[part].amount > figures[whole].amount:
        return [Inconsistency([part, whole], sentence)]
    return []


# Run every check and return the problems found. An empty list means all is well.
def find_inconsistencies(figures: dict[str, Figure]) -> list[Inconsistency]:
    problems = []
    problems += check_not_negative(figures, "receivables_over_60_days_late", "Overdue receivables")
    problems += check_not_negative(figures, "trade_receivables", "Trade receivables")
    problems += check_part_of_whole(
        figures,
        "receivables_over_60_days_late",
        "trade_receivables",
        "Overdue receivables cannot be more than total trade receivables.",
    )
    problems += check_part_of_whole(
        figures,
        "total_current_assets",
        "total_assets",
        "Total current assets cannot be more than total assets.",
    )
    problems += check_part_of_whole(
        figures,
        "total_current_liabilities",
        "total_liabilities",
        "Total current liabilities cannot be more than total liabilities.",
    )
    return problems
