"""Read financial figures from page text and calculate ratios, without any AI.

The rule throughout: a figure that is missing, repeated with different amounts or hard to
read is reported as a problem. It is never guessed and never treated as zero.
"""

# How this file works, step by step:
#   1. read_cells   finds every place on a page where a figure appears
#   2. read_figure  picks one clear amount, or explains why it cannot
#   3. calculate    uses the figures to work out one ratio
#   4. analyse      runs all the steps and returns the full result

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

# The labels accepted for each figure, as a row name or as a column name.
FIGURES: dict[str, tuple[str, ...]] = {
    "revenue": ("revenue",),
    "net_profit": ("net profit", "profit for the year"),
    "total_current_assets": ("total current assets",),
    "total_assets": ("total assets",),
    "total_current_liabilities": ("total current liabilities",),
    "short_term_debt": ("short-term loan", "current portion of borrowings"),
    "long_term_debt": ("long-term loan", "non-current borrowings"),
    "total_liabilities": ("total liabilities",),
    "total_equity": ("total equity",),
    "trade_receivables": ("trade receivables",),
    "receivables_over_60_days_late": ("more than 60 days past due",),
    "operating_cash_flow": ("net cash from operating activities",),
    "interest_paid": ("interest paid",),
    "maintenance_spending": ("maintenance capital expenditure",),
    "principal_due": ("principal due",),
    "interest_due": ("interest due",),
}

# The patterns below are "regular expressions". Each one describes what a piece of
# text looks like, so we can search for it.
# YEAR matches a year such as 2025.
YEAR = re.compile(r"\b20\d\d\b")
# A heading such as "Position (AED)   2025   2024": each column holds one year.
YEAR_COLUMNS = re.compile(r"(?:\s+(?:FY\s*)?20\d\d){2,}$", re.IGNORECASE)
# A row such as "FY 2025   180,000   60,000" under columns named after figures.
YEAR_ROW = re.compile(r"FY\s*(20\d\d)(?: comparative)?\s+(.+)", re.IGNORECASE)
# Matches a number such as 1,400,000 or 250.50.
AMOUNT = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
# Anything that could be meant as an amount, including a dash for "nil".
LOOKS_LIKE_AMOUNT = re.compile(r"[(\-–—]*\d[\d.,]*\)?|[-–—]")
# Matches a currency and its scale, such as "AED" or "AED '000" (thousands).
UNIT = re.compile(r"\b(AED|USD)\b\s*(['’]000|thousands?|millions?)?", re.IGNORECASE)
# Matches a scale without a currency, such as "thousands".
SCALE_WORD = re.compile(r"['’]000|\bthousands?\b|\bmillions?\b", re.IGNORECASE)


@dataclass(frozen=True)
class PageText:
    """The text of one page, and which of the case's files it came from."""

    document_id: UUID
    filename: str
    page_number: int
    text: str

    def __str__(self) -> str:
        return f"{self.filename} page {self.page_number}"


# One number from the documents, such as revenue, and where it was found.
# If it was not found, amount is empty and problem says why.
class Figure(BaseModel):
    name: str
    status: Literal["found", "missing", "unclear"]
    amount: Decimal | None = None
    currency: str | None = None
    year: int | None = None
    document_id: UUID | None = None
    filename: str | None = None
    page_number: int | None = None
    problem: str | None = None


# One calculated result, such as the current ratio, and how it compares with its limit.
class Ratio(BaseModel):
    name: str
    question: str
    formula: str
    unit: Literal["times", "percent"]
    value: Decimal | None = None
    problem: str | None = None
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    # None means "not checked": there is no limit, or no value to compare with it.
    needs_review: bool | None = None


# Everything the results screen needs.
class Analysis(BaseModel):
    figures: list[Figure]
    ratios: list[Ratio]
    warnings: list[str]


def parse_amount(token: str) -> Decimal | None:
    """'1,400,000' or '(90,000)', where brackets mean a negative amount."""
    # Accountants write negative numbers in brackets: (90,000) means -90,000.
    negative = token.startswith("(") and token.endswith(")")
    digits = token[1:-1] if negative else token.removeprefix("-")
    # If the text is not a proper number, return None. We never guess.
    if not AMOUNT.fullmatch(digits):
        return None
    # Remove the commas, then turn the text into an exact number.
    amount = Decimal(digits.replace(",", ""))
    return -amount if negative or token.startswith("-") else amount


def page_unit(text: str) -> tuple[str, int] | None:
    """The currency and multiplier a page states, or None if that is not clear."""
    # Collect every currency and scale on the page, such as ("AED", 1000).
    # This is a set, so repeats are stored only once.
    units = {
        (
            currency.upper(),
            1 if not scale else 1_000_000 if scale.lower().startswith("m") else 1_000,
        )
        for currency, scale in UNIT.findall(text)
    }
    # No unit, or more than one? Then we cannot be sure, so return None.
    if len(units) != 1:
        return None
    [(currency, multiplier)] = units
    # "In thousands of AED" states a scale that UNIT did not connect to the currency.
    if multiplier == 1 and SCALE_WORD.search(text):
        return None
    return currency, multiplier


@dataclass(frozen=True)
class Cell:
    """One place where a figure appears. The amount is None if it cannot be read safely."""

    page: PageText
    year: int | None
    amount: Decimal | None


# Find every place where one figure appears on one page.
# It understands three layouts:
#   - a simple row:           Revenue   4,200,000
#   - one column per year:    Revenue   4,800,000   4,000,000
#   - one row per year:       FY 2025   180,000     60,000
def read_cells(name: str, page: PageText) -> list[Cell]:
    labels = FIGURES[name]
    # If the page mentions only one year, all of its amounts belong to that year.
    stated_years = {int(year) for year in YEAR.findall(page.text)}
    only_year = stated_years.pop() if len(stated_years) == 1 else None
    year_columns: list[int] = []
    named_columns: list[str] = []
    cells = []

    # Go through the page one line at a time.
    for line in page.text.splitlines():
        line = line.strip()
        # Is this line a heading with years? Remember the years for the rows below it.
        # (:= saves the result and checks it in the same step.)
        if header := YEAR_COLUMNS.search(line):
            year_columns = [int(year) for year in YEAR.findall(header.group())]
            continue
        # Is this line a heading with figure names? Split it where there are 2 or more
        # spaces, and remember the names for the rows below it.
        columns = [part.lower() for part in re.split(r"\s{2,}", line)][1:]
        if len(columns) > 1 and any(column in labels for column in columns):
            named_columns = columns
            continue

        # Is this a row for one year, under a heading with figure names?
        # Take the amount that stands in the same position as our figure's name.
        if named_columns and (row := YEAR_ROW.fullmatch(line)):
            amounts = row.group(2).split()
            position = next(i for i, column in enumerate(named_columns) if column in labels)
            readable = len(amounts) == len(named_columns)
            amount = parse_amount(amounts[position]) if readable else None
            cells.append(Cell(page, int(row.group(1)), amount))
            continue

        # Otherwise, check if the line starts with one of our labels, such as "revenue".
        for label in labels:
            if not line.lower().startswith(label):
                continue
            # A share such as 12.50% beside an amount is not another amount.
            tokens = [token for token in line[len(label) :].split() if token[-1] != "%"]
            # Skip lines such as "Revenue growth was strong", which hold words, not amounts.
            if not tokens or not all(LOOKS_LIKE_AMOUNT.fullmatch(token) for token in tokens):
                continue
            # One amount for each year: pair each year with its amount.
            if year_columns and len(tokens) == len(year_columns):
                cells += [
                    Cell(page, year, parse_amount(token))
                    for year, token in zip(year_columns, tokens, strict=True)
                ]
            else:
                # Exactly one amount is clear. Anything else is saved as None, meaning "unclear".
                clear = len(tokens) == 1 and not year_columns
                amount = parse_amount(tokens[0]) if clear else None
                cells.append(Cell(page, only_year, amount))
    return cells


def read_figure(name: str, pages: Sequence[PageText]) -> Figure:
    """The figure for the latest year found in any of the pages."""
    # Search all pages of all documents.
    cells = [cell for page in pages for cell in read_cells(name, page)]
    if not cells:
        return Figure(name=name, status="missing", problem="Not found in the documents.")
    # Find the newest year. Older years are not used.
    years = [cell.year for cell in cells if cell.year is not None]
    latest = max(years, default=None)
    # Cells without a year are kept, so a possible conflict is reported and not hidden.
    cells = [cell for cell in cells if cell.year in (latest, None)]

    # A small helper, so we do not repeat the source details three times below.
    def result(page: PageText, **fields) -> Figure:
        return Figure(
            name=name,
            document_id=page.document_id,
            filename=page.filename,
            page_number=page.page_number,
            **fields,
        )

    # Collect the different amounts. A set keeps each amount once, so if all places
    # agree, it ends up with exactly one item.
    values = set()
    for cell in cells:
        if cell.amount is None:
            problem = f"{cell.page} does not show one clear amount."
            return result(cell.page, status="unclear", problem=problem)
        unit = page_unit(cell.page.text)
        if unit is None:
            problem = f"{cell.page} does not state one clear currency unit."
            return result(cell.page, status="unclear", problem=problem)
        currency, multiplier = unit
        # "250" on a page in thousands really means 250,000.
        values.add((cell.amount * multiplier, currency))
    if len(values) > 1:
        # Name every place and choose none of them.
        places = ", ".join(dict.fromkeys(str(cell.page) for cell in cells))
        return Figure(name=name, status="unclear", problem=f"Different amounts in {places}.")
    [(amount, currency)] = values
    return result(cells[0].page, status="found", amount=amount, currency=currency, year=latest)


# The recipe for one ratio: its name, which figures it needs and how to divide them.
@dataclass(frozen=True)
class RatioRule:
    name: str
    question: str
    formula: str
    unit: Literal["times", "percent"]
    inputs: tuple[str, ...]
    # Takes the inputs in order and returns the top and bottom of the division.
    parts: Callable[..., tuple[Decimal, Decimal]]
    minimum: Decimal | None = None
    maximum: Decimal | None = None


# Illustrative definitions and limits, not a real lender's credit policy.
RATIOS = (
    RatioRule(
        "debt_service_coverage",
        "Can it pay its loan payments?",
        "(Operating cash flow + interest paid − maintenance spending) ÷ (principal due + interest due)",
        "times",
        (
            "operating_cash_flow",
            "interest_paid",
            "maintenance_spending",
            "principal_due",
            "interest_due",
        ),
        # Statements show payments with or without brackets, so only their size counts.
        lambda cash, paid, maintenance, principal, interest: (
            cash + abs(paid) - abs(maintenance),
            abs(principal) + abs(interest),
        ),
        minimum=Decimal("1.25"),
    ),
    RatioRule(
        "current_ratio",
        "Can it pay its bills over the next year?",
        "Total current assets ÷ total current liabilities",
        "times",
        ("total_current_assets", "total_current_liabilities"),
        lambda assets, liabilities: (assets, liabilities),
        minimum=Decimal("1.20"),
    ),
    RatioRule(
        "overdue_share",
        "Are its customers paying late?",
        "Receivables more than 60 days late ÷ trade receivables",
        "percent",
        ("receivables_over_60_days_late", "trade_receivables"),
        lambda late, receivables: (late, receivables),
        maximum=Decimal("10"),
    ),
    RatioRule(
        "debt_to_equity",
        "Does it depend heavily on loans?",
        "(Short-term debt + long-term debt) ÷ total equity",
        "times",
        ("short_term_debt", "long_term_debt", "total_equity"),
        lambda short, long, equity: (short + long, equity),
    ),
    RatioRule(
        "net_profit_margin",
        "Does it make a profit on its sales?",
        "Net profit ÷ revenue",
        "percent",
        ("net_profit", "revenue"),
        lambda profit, revenue: (profit, revenue),
    ),
)


# Work out one ratio, or explain why it cannot be calculated.
def calculate(rule: RatioRule, figures: dict[str, Figure]) -> Ratio:
    ratio = Ratio(
        name=rule.name,
        question=rule.question,
        formula=rule.formula,
        unit=rule.unit,
        minimum=rule.minimum,
        maximum=rule.maximum,
    )
    # Get the figures this ratio needs, then check that they can be used together.
    inputs = [figures[name] for name in rule.inputs]
    unusable = [figure.name.replace("_", " ") for figure in inputs if figure.status != "found"]
    if unusable:
        ratio.problem = f"Needs a clear figure for: {', '.join(unusable)}."
    elif len({figure.currency for figure in inputs}) > 1:
        ratio.problem = "The figures are in different currencies."
    elif len({figure.year for figure in inputs} - {None}) > 1:
        ratio.problem = "The figures are from different years."
    else:
        # All checks passed. A ratio is simply top divided by bottom.
        top, bottom = rule.parts(*(figure.amount for figure in inputs))
        if bottom <= 0:
            ratio.problem = "Cannot be calculated, because the amount to divide by is not above zero."
        else:
            # Multiply by 100 for a percentage, then round to 2 decimals for display.
            value = top / bottom * (100 if rule.unit == "percent" else 1)
            ratio.value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            # Compare the exact value: 1.249 is shown as 1.25 but is still below 1.25.
            if rule.minimum is not None:
                ratio.needs_review = value < rule.minimum
            elif rule.maximum is not None:
                ratio.needs_review = value > rule.maximum
    return ratio


# The main function: read all figures, look for warnings and calculate all ratios.
def analyse(pages: Sequence[PageText]) -> Analysis:
    # Read every figure and store it under its name.
    figures = {name: read_figure(name, pages) for name in FIGURES}
    warnings = []
    years = sorted({figure.year for figure in figures.values() if figure.year is not None})
    if len(years) > 1:
        warnings.append(
            f"The figures come from different years: {', '.join(map(str, years))}. "
            "Check that all the latest statements are uploaded."
        )
    # A basic accounting rule: total assets = total liabilities + total equity.
    # If the numbers break this rule, something in the documents is wrong.
    sheet = [figures[n] for n in ("total_assets", "total_liabilities", "total_equity")]
    # Only check the rule when all three figures were found, in one currency and one year.
    comparable = (
        all(figure.status == "found" for figure in sheet)
        and len({figure.currency for figure in sheet}) == 1
        and len({figure.year for figure in sheet} - {None}) <= 1
    )
    if comparable:
        assets, liabilities, equity = (figure.amount for figure in sheet)
        if assets != liabilities + equity:
            warnings.append(
                "Total assets do not equal total liabilities plus total equity. "
                "Check the documents before using these ratios."
            )
    return Analysis(
        figures=list(figures.values()),
        ratios=[calculate(rule, figures) for rule in RATIOS],
        warnings=warnings,
    )
