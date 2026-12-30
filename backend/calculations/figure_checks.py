# Checks whether some figures can be used together: found, in one currency, for periods
# that fit, and without contradictions. The ratios and the charts use the same checks,
# so a chart never shows amounts that a ratio refused.

from calculations.sanity import Inconsistency
from pdf.periods import is_established, why_periods_differ
from validations.results import Figure, Period

MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]  # fmt: skip

FREQUENCY_WORDS = {
    "annual": "year",
    "half_year": "six months",
    "quarterly": "quarter",
    "monthly": "month",
}


# The only figure that comes from the loan request, not from the company's statements.
LOAN_FIGURE = "new_loan_payments"


# The different years of some figures, oldest first. Figures without a year are left out.
def find_different_years(figures: list[Figure]) -> list[int]:
    # A set keeps each different value only once.
    years = {figure.year for figure in figures if figure.year is not None}
    return sorted(years)


def have_same_currency(figures: list[Figure]) -> bool:
    currencies = {figure.currency for figure in figures}
    return len(currencies) == 1


# A period in words, such as "year ended 31 December 2025" or "as at 31 December 2025".
def describe_period(period: Period) -> str:
    end_text = None
    if period.end is not None:
        end = period.end
        end_text = f"{end.day} {MONTH_NAMES[end.month - 1]} {end.year}"

    if period.measurement == "point_in_time" and end_text is not None:
        return f"as at {end_text}"
    if period.frequency is not None and end_text is not None:
        return f"{FREQUENCY_WORDS[period.frequency]} ended {end_text}"
    if period.frequency is not None and period.financial_year is not None:
        return f"{FREQUENCY_WORDS[period.frequency]}, {period.financial_year}"
    return "period not clear"


# Check that the figures of one ratio belong to periods that fit together.
# Returns the problem in one sentence, or None if the periods fit.
def check_periods(needed: list[Figure]) -> str | None:
    # The new loan has no period: it covers its first 12 months. Every other figure needs
    # one, whether it was read from a document or entered by the analyst (spec 17).
    from_statements = []
    for figure in needed:
        if figure.name != LOAN_FIGURE:
            from_statements.append(figure)

    # Step 1: every figure needs a period we could read.
    unclear = []
    for figure in from_statements:
        if not is_established(figure.period):
            unclear.append(figure.name.replace("_", " "))
    if unclear:
        return f"The reporting period is not clear for: {', '.join(unclear)}."

    # Step 2: all the periods must match the first one.
    for figure in from_statements[1:]:
        first = from_statements[0]
        if why_periods_differ(first.period, figure.period) is not None:
            return (
                "The figures cover different periods: "
                f"{first.name.replace('_', ' ')} ({describe_period(first.period)}), "
                f"{figure.name.replace('_', ' ')} ({describe_period(figure.period)})."
            )

    # Step 3: the new loan's payments are for a full year, so the rest must be yearly too.
    uses_new_loan = len(from_statements) < len(needed)
    if uses_new_loan:
        for figure in from_statements:
            is_flow = figure.period.measurement == "period"
            if is_flow and figure.period.frequency != "annual":
                return "The new loan payments cover a full year, but the other figures do not."
    return None


# Check that some figures can be used together, in a ratio or in a chart.
# Returns the problem in one sentence, or None if all is well.
def why_not_usable(
    names: list[str], figures: dict[str, Figure], inconsistencies: list[Inconsistency]
) -> str | None:
    needed = [figures[name] for name in names]

    not_found = []
    for figure in needed:
        if figure.status != "found":
            not_found.append(figure.name.replace("_", " "))
    if not_found:
        return f"Needs a clear figure for: {', '.join(not_found)}."

    if not have_same_currency(needed):
        return "The figures are in different currencies."

    if len(find_different_years(needed)) > 1:
        return "The figures are from different years."

    period_problem = check_periods(needed)
    if period_problem is not None:
        return period_problem

    # A figure that breaks a basic rule, such as a negative amount owed, is not used.
    for inconsistency in inconsistencies:
        for name in inconsistency.figures:
            if name in names:
                return f"The figures are inconsistent: {inconsistency.problem}"

    return None
