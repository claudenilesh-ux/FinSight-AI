# Finds financial figures, such as revenue, in the text of the PDFs. No AI is used.
#
# How to read this file: start at the bottom.
#   1. read_figure   gives the final answer for one figure (read_figure_for_year: one year)
#   2. find_cells    finds every place on one page where that figure appears
#   3. the small functions above them each do one simple job
#
# The most important rule: if a figure is missing, unclear or different in two places,
# we report a problem. We never guess, and we never use zero instead.

import re
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from pdf.amounts import LOOKS_LIKE_AMOUNT, find_currency, parse_amount
from pdf.periods import is_established, period_of_cell, read_page_period, why_periods_differ
from validations.results import Figure, Period

# The figures we look for, and the words that companies use for them.
FIGURES = {
    "revenue": ["revenue"],
    "net_profit": ["net profit", "profit for the year"],
    "total_current_assets": ["total current assets"],
    "total_assets": ["total assets"],
    "total_current_liabilities": ["total current liabilities"],
    "short_term_debt": ["short-term loan", "current portion of borrowings"],
    "long_term_debt": ["long-term loan", "non-current borrowings"],
    "total_liabilities": ["total liabilities"],
    "total_equity": ["total equity"],
    "trade_receivables": ["trade receivables"],
    "receivables_over_60_days_late": ["more than 60 days past due"],
    "operating_cash_flow": ["net cash from operating activities"],
    "interest_paid": ["interest paid"],
    "maintenance_spending": ["maintenance capital expenditure"],
    "principal_due": ["principal due"],
    "interest_due": ["interest due"],
}

# Patterns that find years. See pdf/amounts.py for what a pattern is.
# A year such as 2025.
YEAR = re.compile(r"\b20\d\d\b")
# A heading that ends with two or more years: "Position (AED)   2025   2024".
YEAR_HEADING = re.compile(r"(?:\s+(?:FY\s*)?20\d\d){2,}$", re.IGNORECASE)
# A row that starts with a year: "FY 2025   180,000   60,000".
YEAR_ROW = re.compile(r"FY\s*(20\d\d)(?: comparative)?\s+(.+)", re.IGNORECASE)


# A dataclass is a simple object that only holds some values.
# This one is the text of one page, and which file it came from.
@dataclass
class PageText:
    document_id: UUID
    filename: str
    page_number: int
    text: str

    # Used in messages, for example "balance-sheet.pdf page 2".
    def place(self) -> str:
        return f"{self.filename} page {self.page_number}"


# One place where a figure appears.
# The year or the amount is None if we could not read it safely.
@dataclass
class Cell:
    page: PageText
    year: int | None
    amount: Decimal | None
    # The financial period of this amount, such as the year ended 31 December 2025.
    period: Period


# "2025 and 2024" becomes [2025, 2024].
def find_years(text: str) -> list[int]:
    return [int(year) for year in YEAR.findall(text)]


# If the page mentions only one year, all of its amounts belong to that year.
def find_only_year(page_text: str) -> int | None:
    # A set keeps each different value only once.
    years = set(find_years(page_text))
    if len(years) == 1:
        return years.pop()
    return None


# Get the column names from a heading. Columns are separated by 2 or more spaces.
# "Year   Principal due   Interest due" becomes ["principal due", "interest due"].
def split_heading(line: str) -> list[str]:
    parts = re.split(r"\s{2,}", line.lower())
    return parts[1:]  # Leave out the first part. It names the rows.


# In which column is our figure? The first column is 0. None means it is not there.
def find_column(columns: list[str], labels: list[str]) -> int | None:
    for position, column in enumerate(columns):
        if column in labels:
            return position
    return None


# Read the amount in one column of a row such as "180,000   60,000".
def read_column(row_text: str, position: int, column_count: int) -> Decimal | None:
    amounts = row_text.split()
    # A different number of amounts and columns means we cannot match them safely.
    if len(amounts) != column_count:
        return None
    return parse_amount(amounts[position])


# Get the amounts that follow a label. "4,200,000   12.50%" becomes ["4,200,000"].
# Returns an empty list if the text holds words, such as "growth was strong".
def split_amounts(text: str) -> list[str]:
    amounts = []
    for word in text.split():
        # A percentage beside an amount is not another amount.
        if word.endswith("%"):
            continue
        if not LOOKS_LIKE_AMOUNT.fullmatch(word):
            return []
        amounts.append(word)
    return amounts


# Find every place where one figure appears on one page. It understands three layouts:
#   A. a heading with years:          Position            2025        2024
#      and a row with a label:        Revenue        4,800,000   4,000,000
#   B. a heading with figure names:   Year       Principal due   Interest due
#      and a row for each year:       FY 2025          180,000         60,000
#   C. only a label and an amount:    Revenue        4,200,000
def find_cells(name: str, page: PageText) -> list[Cell]:
    labels = FIGURES[name]
    only_year = find_only_year(page.text)
    page_period = read_page_period(page.text)
    cells = []

    # A small helper, so each place below gets its period in the same way.
    # fy_label is True when the column or row was written as "FY 2025".
    def make_cell(year: int | None, amount: Decimal | None, fy_label: bool) -> Cell:
        period = period_of_cell(name, page_period, year, fy_label)
        return Cell(page, year, amount, period)

    # We remember the last headings, because they explain the rows below them.
    year_columns = []
    year_columns_are_fy = False
    name_columns = []
    our_column = None

    for line in page.text.splitlines():
        line = line.strip()

        # Layout A: this line is a heading with years.
        year_heading = YEAR_HEADING.search(line)
        if year_heading:
            year_columns = find_years(year_heading.group())
            year_columns_are_fy = "fy" in year_heading.group().lower()
            continue

        # Layout B: this line is a heading with figure names, and ours is one of them.
        columns = split_heading(line)
        position = find_column(columns, labels)
        if len(columns) > 1 and position is not None:
            name_columns = columns
            our_column = position
            continue

        # Layout B: this line is a row for one year, below such a heading.
        year_row = YEAR_ROW.fullmatch(line)
        if year_row and our_column is not None:
            year = int(year_row.group(1))
            amount = read_column(year_row.group(2), our_column, len(name_columns))
            cells.append(make_cell(year, amount, fy_label=True))
            continue

        # Layouts A and C: this line starts with one of our labels.
        for label in labels:
            if not line.lower().startswith(label):
                continue
            amounts = split_amounts(line[len(label) :])
            if len(amounts) == 0:
                continue

            if year_columns and len(amounts) == len(year_columns):
                # Layout A: the first amount belongs to the first year, and so on.
                for year, amount in zip(year_columns, amounts):
                    cells.append(make_cell(year, parse_amount(amount), year_columns_are_fy))
            elif len(amounts) == 1 and not year_columns:
                # Layout C: exactly one amount.
                cells.append(make_cell(only_year, parse_amount(amounts[0]), fy_label=False))
            else:
                # The amounts do not match the years, so this place is not clear.
                cells.append(make_cell(only_year, None, fy_label=False))

    return cells


# The answer when we found the figure but cannot trust it.
def unclear_figure(name: str, page: PageText, problem: str) -> Figure:
    return Figure(
        name=name,
        status="unclear",
        document_id=page.document_id,
        filename=page.filename,
        page_number=page.page_number,
        problem=problem,
    )


# "a.pdf page 1, b.pdf page 2": every place where the figure was found, each once.
def list_places(cells: list[Cell]) -> str:
    places = []
    for cell in cells:
        if cell.page.place() not in places:
            places.append(cell.page.place())
    return ", ".join(places)


# True when every place belongs to the same period (or none of them has a clear period).
def periods_agree(cells: list[Cell]) -> bool:
    first = cells[0].period
    for cell in cells[1:]:
        if is_established(cell.period) != is_established(first):
            return False
        if why_periods_differ(first, cell.period) is not None:
            return False
    return True


# The period with the most details. "Year ended 31 December 2025" says more than "FY 2025".
def fullest_period(cells: list[Cell]) -> Period:
    for cell in cells:
        if cell.period.end is not None:
            return cell.period
    return cells[0].period


# Every place where one figure appears, in all the pages of a case.
def find_all_cells(name: str, pages: list[PageText]) -> list[Cell]:
    all_cells = []
    for page in pages:
        all_cells.extend(find_cells(name, page))
    return all_cells


# The latest year of the places, or None when no place has a year.
def latest_year_of(cells: list[Cell]) -> int | None:
    latest_year = None
    for cell in cells:
        if cell.year is None:
            continue
        if latest_year is None or cell.year > latest_year:
            latest_year = cell.year
    return latest_year


# Find one figure in all the pages of a case. The latest year is used.
def read_figure(name: str, pages: list[PageText]) -> Figure:
    all_cells = find_all_cells(name, pages)
    return figure_for_year(name, all_cells, latest_year_of(all_cells))


# Find one figure for one year, such as revenue in 2023 (spec 13a, R1).
def read_figure_for_year(name: str, pages: list[PageText], year: int | None) -> Figure:
    all_cells = find_all_cells(name, pages)
    return figure_for_year(name, all_cells, year)


# The answer for one figure and one year, from every place where the figure appears.
def figure_for_year(name: str, all_cells: list[Cell], year: int | None) -> Figure:
    # Step 1: was the figure found anywhere?
    if len(all_cells) == 0:
        return Figure(name=name, status="missing", problem="Not found in the documents.")

    # Step 2: find the latest year.
    latest_year = latest_year_of(all_cells)

    # Step 3: keep the places of the year asked for. For the latest year we also keep
    # places without a year, so that a possible conflict is reported and not hidden.
    cells = []
    for cell in all_cells:
        if cell.year == year:
            cells.append(cell)
        elif cell.year is None and year == latest_year:
            cells.append(cell)
    if len(cells) == 0:
        return Figure(name=name, status="missing", problem=f"Not found for {year}.")

    # Step 4: read each place, and collect the different answers.
    answers = []
    for cell in cells:
        if cell.amount is None:
            problem = f"{cell.page.place()} does not show one clear amount."
            return unclear_figure(name, cell.page, problem)

        currency_and_multiplier = find_currency(cell.page.text)
        if currency_and_multiplier is None:
            problem = f"{cell.page.place()} does not state one clear currency unit."
            return unclear_figure(name, cell.page, problem)

        currency, multiplier = currency_and_multiplier
        # "250" on a page in thousands really means 250,000.
        answer = (cell.amount * multiplier, currency)
        if answer not in answers:
            answers.append(answer)

    # Step 5: two different answers? Name every place, and choose none of them.
    if len(answers) > 1:
        problem = f"Different amounts in {list_places(cells)}."
        return Figure(name=name, status="unclear", problem=problem)

    # Step 6: the same amount for two different periods, such as a quarter and a year?
    # Then we cannot tell which period it belongs to.
    if not periods_agree(cells):
        problem = f"Found for different periods in {list_places(cells)}."
        return Figure(name=name, status="unclear", problem=problem)

    # Step 7: all places agree, so this is our figure.
    amount, currency = answers[0]
    first_page = cells[0].page
    return Figure(
        name=name,
        status="found",
        amount=amount,
        currency=currency,
        year=year,
        period=fullest_period(cells),
        document_id=first_page.document_id,
        filename=first_page.filename,
        page_number=first_page.page_number,
    )
