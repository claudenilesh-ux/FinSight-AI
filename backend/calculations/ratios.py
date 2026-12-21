# Calculates the ratios from the figures. No AI is used.
#
# How to read this file: start at the bottom.
#   1. analyse           is the main function. It returns everything the screen shows
#   2. calculate_ratio   works out one ratio
#   3. the small functions above them each do one simple job
# The ratios themselves are listed in ratio_rules.py.

from decimal import ROUND_HALF_UP, Decimal

from calculations.ratio_rules import RATIOS, RatioRule
from calculations.sanity import Inconsistency, find_inconsistencies
from pdf.figures import FIGURES, PageText, read_figure
from pdf.periods import is_established, why_periods_differ
from validations.results import Analysis, DocumentCheck, Figure, Period, Ratio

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
    # The new loan does not come from a document. It covers its first 12 months.
    from_documents = []
    for figure in needed:
        if figure.document_id is not None:
            from_documents.append(figure)

    # Step 1: every figure needs a period we could read.
    unclear = []
    for figure in from_documents:
        if not is_established(figure.period):
            unclear.append(figure.name.replace("_", " "))
    if unclear:
        return f"The reporting period is not clear for: {', '.join(unclear)}."

    # Step 2: all the periods must match the first one.
    for figure in from_documents[1:]:
        first = from_documents[0]
        if why_periods_differ(first.period, figure.period) is not None:
            return (
                "The figures cover different periods: "
                f"{first.name.replace('_', ' ')} ({describe_period(first.period)}), "
                f"{figure.name.replace('_', ' ')} ({describe_period(figure.period)})."
            )

    # Step 3: the new loan's payments are for a full year, so the rest must be yearly too.
    uses_new_loan = len(from_documents) < len(needed)
    if uses_new_loan:
        for figure in from_documents:
            is_flow = figure.period.measurement == "period"
            if is_flow and figure.period.frequency != "annual":
                return "The new loan payments cover a full year, but the other figures do not."
    return None


# True means needs review, False means within limit, None means there is no limit.
def needs_review(value: Decimal, rule: RatioRule) -> bool | None:
    if rule.minimum is not None:
        return value < rule.minimum
    if rule.maximum is not None:
        return value > rule.maximum
    return None


# Work out one ratio. If that is not possible, the answer says why.
def calculate_ratio(
    rule: RatioRule, figures: dict[str, Figure], inconsistencies: list[Inconsistency]
) -> Ratio:
    # Start with a ratio that has no value yet.
    ratio = Ratio(
        name=rule.name,
        question=rule.question,
        formula=rule.formula,
        unit=rule.unit,
        minimum=rule.minimum,
        maximum=rule.maximum,
    )

    # Get the figures this ratio needs, and check that we can use them together.
    needed = [figures[name] for name in rule.needs]

    not_found = []
    for figure in needed:
        if figure.status != "found":
            not_found.append(figure.name.replace("_", " "))
    if not_found:
        ratio.problem = f"Needs a clear figure for: {', '.join(not_found)}."
        return ratio

    if not have_same_currency(needed):
        ratio.problem = "The figures are in different currencies."
        return ratio

    if len(find_different_years(needed)) > 1:
        ratio.problem = "The figures are from different years."
        return ratio

    period_problem = check_periods(needed)
    if period_problem is not None:
        ratio.problem = period_problem
        return ratio

    # A figure that breaks a basic rule, such as a negative amount owed, is not used.
    for inconsistency in inconsistencies:
        for name in inconsistency.figures:
            if name in rule.needs:
                ratio.problem = f"The figures are inconsistent: {inconsistency.problem}"
                return ratio

    # All checks passed. Get the two amounts to divide.
    amounts = {figure.name: figure.amount for figure in needed}
    top, bottom = rule.top_and_bottom(amounts)
    if bottom <= 0:
        ratio.problem = "Cannot be calculated, because the amount to divide by is not above zero."
        return ratio

    value = top / bottom
    if rule.unit == "percent":
        value = value * 100

    # The screen shows 2 decimals, but the limit is compared with the exact value.
    # So 1.249 is shown as 1.25, and it is still below a limit of 1.25.
    ratio.value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ratio.needs_review = needs_review(value, rule)
    return ratio


# Check a basic accounting rule: total assets = total liabilities + total equity.
# If the figures break this rule, something in the documents is wrong.
def balance_sheet_is_wrong(figures: dict[str, Figure]) -> bool:
    assets = figures["total_assets"]
    liabilities = figures["total_liabilities"]
    equity = figures["total_equity"]
    balance_sheet = [assets, liabilities, equity]

    # We can only check it with all three figures, in one currency and from one year.
    for figure in balance_sheet:
        if figure.status != "found":
            return False
    if not have_same_currency(balance_sheet):
        return False
    if len(find_different_years(balance_sheet)) > 1:
        return False
    if check_periods(balance_sheet) is not None:
        return False

    return assets.amount != liabilities.amount + equity.amount


# The main function. It needs the text of the pages that may be used, the cost of the
# new loan, and what was checked about each document (see checks/documents.py).
def analyse(
    pages: list[PageText], new_loan: Figure, documents: list[DocumentCheck] | None = None
) -> Analysis:
    if documents is None:
        documents = []

    # Step 1: read every figure, and store it under its name.
    figures = {}
    for name in FIGURES:
        figures[name] = read_figure(name, pages)
    # The new loan is not in the PDFs. It was calculated from the case.
    figures[new_loan.name] = new_loan

    # Step 2: look for things the analyst should know.
    warnings = []
    for document in documents:
        if not document.use_for_calculations:
            warnings.append(f"{document.filename} is not used for the ratios. {document.problem}")
    years = find_different_years(list(figures.values()))
    if len(years) > 1:
        year_list = ", ".join(str(year) for year in years)
        warnings.append(
            f"The figures come from different years: {year_list}. "
            "Check that all the latest statements are uploaded."
        )
    unclear_periods = []
    for figure in figures.values():
        if figure.status == "found" and figure.document_id is not None:
            if not is_established(figure.period):
                unclear_periods.append(figure.name.replace("_", " "))
    if unclear_periods:
        warnings.append(
            "The reporting period (for example the year or quarter ended on a date) "
            f"could not be found for: {', '.join(unclear_periods)}. "
            "Ratios that use them are not calculated."
        )
    inconsistencies = find_inconsistencies(figures)
    for inconsistency in inconsistencies:
        warnings.append(
            f"Inconsistent figures: {inconsistency.problem} Check the documents."
        )
    if balance_sheet_is_wrong(figures):
        warnings.append(
            "Total assets do not equal total liabilities plus total equity. "
            "Check the documents before using these ratios."
        )

    # Step 3: calculate every ratio.
    ratios = []
    for rule in RATIOS:
        ratios.append(calculate_ratio(rule, figures, inconsistencies))

    return Analysis(
        documents=documents, figures=list(figures.values()), ratios=ratios, warnings=warnings
    )
