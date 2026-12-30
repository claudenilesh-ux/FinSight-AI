# Calculates the ratios from the figures. No AI is used.
#
# How to read this file: start at the bottom.
#   1. analyse           is the main function. It returns everything the screen shows
#   2. calculate_ratio   works out one ratio
#   3. the small functions above them each do one simple job
# The ratios themselves are listed in ratio_rules.py.

from decimal import ROUND_HALF_UP, Decimal

from calculations.charts import build_charts
from calculations.corrections import apply_corrections, entered_names, entered_sentence
from calculations.figure_checks import (
    LOAN_FIGURE,
    check_periods,
    find_different_years,
    have_same_currency,
    why_not_usable,
)
from calculations.ratio_rules import RATIOS, RatioRule
from calculations.sanity import Inconsistency, find_inconsistencies
from pdf.figures import FIGURES, PageText, read_figure
from pdf.periods import is_established
from validations.results import Analysis, DocumentCheck, Figure, Ratio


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
        # Always said, also when the ratio has no value (spec 17).
        entered_figures=entered_names([figures[name] for name in rule.needs]),
    )

    # Get the figures this ratio needs, and check that we can use them together.
    ratio.problem = why_not_usable(rule.needs, figures, inconsistencies)
    if ratio.problem is not None:
        return ratio

    # All checks passed. Get the two amounts to divide.
    amounts = {name: figures[name].amount for name in rule.needs}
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
# new loan, what was checked about each document (see checks/document_checks.py), and the
# figures the analyst entered by hand (see corrections.py).
def analyse(
    pages: list[PageText],
    new_loan: Figure,
    documents: list[DocumentCheck] | None = None,
    corrections: list | None = None,
) -> Analysis:
    if documents is None:
        documents = []
    if corrections is None:
        corrections = []

    # Step 1: read every figure, and store it under its name.
    figures = {}
    for name in FIGURES:
        figures[name] = read_figure(name, pages)
    apply_corrections(figures, corrections)
    # The new loan is not in the PDFs. It was calculated from the case.
    figures[new_loan.name] = new_loan

    # Step 2: look for things the analyst should know.
    warnings = []
    for document in documents:
        if not document.use_for_calculations:
            warnings.append(f"{document.filename} is not used for the ratios. {document.problem}")
    entered = entered_sentence(list(figures.values()))
    if entered is not None:
        warnings.append(f"{entered} Check the reasons under Figures used.")
    years = find_different_years(list(figures.values()))
    if len(years) > 1:
        year_list = ", ".join(str(year) for year in years)
        warnings.append(
            f"The figures come from different years: {year_list}. "
            "Check that all the latest statements are uploaded."
        )
    unclear_periods = []
    for figure in figures.values():
        if figure.status == "found" and figure.name != LOAN_FIGURE:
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

    # Step 4: the amounts for the charts, from the same figures.
    charts = build_charts(figures, inconsistencies)

    return Analysis(
        documents=documents,
        figures=list(figures.values()),
        ratios=ratios,
        warnings=warnings,
        charts=charts,
    )
