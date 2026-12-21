# Calculates the ratios from the figures. No AI is used.
#
# How to read this file: start at the bottom.
#   1. analyse           is the main function. It returns everything the screen shows
#   2. calculate_ratio   works out one ratio
#   3. the small functions above them each do one simple job
# The ratios themselves are listed in ratio_rules.py.

from decimal import ROUND_HALF_UP, Decimal

from calculations.ratio_rules import RATIOS, RatioRule
from pdf.figures import FIGURES, PageText, read_figure
from validations.results import Analysis, Figure, Ratio


# The different years of some figures, oldest first. Figures without a year are left out.
def find_different_years(figures: list[Figure]) -> list[int]:
    # A set keeps each different value only once.
    years = {figure.year for figure in figures if figure.year is not None}
    return sorted(years)


def have_same_currency(figures: list[Figure]) -> bool:
    currencies = {figure.currency for figure in figures}
    return len(currencies) == 1


# True means needs review, False means within limit, None means there is no limit.
def needs_review(value: Decimal, rule: RatioRule) -> bool | None:
    if rule.minimum is not None:
        return value < rule.minimum
    if rule.maximum is not None:
        return value > rule.maximum
    return None


# Work out one ratio. If that is not possible, the answer says why.
def calculate_ratio(rule: RatioRule, figures: dict[str, Figure]) -> Ratio:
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

    return assets.amount != liabilities.amount + equity.amount


# The main function. It needs the text of all pages and the cost of the new loan.
def analyse(pages: list[PageText], new_loan: Figure) -> Analysis:
    # Step 1: read every figure, and store it under its name.
    figures = {}
    for name in FIGURES:
        figures[name] = read_figure(name, pages)
    # The new loan is not in the PDFs. It was calculated from the case.
    figures[new_loan.name] = new_loan

    # Step 2: look for things the analyst should know.
    warnings = []
    years = find_different_years(list(figures.values()))
    if len(years) > 1:
        year_list = ", ".join(str(year) for year in years)
        warnings.append(
            f"The figures come from different years: {year_list}. "
            "Check that all the latest statements are uploaded."
        )
    if balance_sheet_is_wrong(figures):
        warnings.append(
            "Total assets do not equal total liabilities plus total equity. "
            "Check the documents before using these ratios."
        )

    # Step 3: calculate every ratio.
    ratios = [calculate_ratio(rule, figures) for rule in RATIOS]

    return Analysis(figures=list(figures.values()), ratios=ratios, warnings=warnings)
