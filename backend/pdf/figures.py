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
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

from pdf.amounts import LOOKS_LIKE_AMOUNT, find_currency, parse_amount
from pdf.headings import (
    MENTIONS_NOTES,
    ColumnHeading,
    ends_future_table,
    has_date,
    has_notes_column,
    looks_like_note,
    read_column_heading,
)
from pdf.periods import (
    PagePeriod,
    is_established,
    period_of_cell,
    read_page_period,
    why_periods_differ,
)
from pdf.wordings import (
    BORROWING,
    DEBT_FIGURES,
    OTHER_WORDINGS,
    SECTION_WORDINGS,
    is_not_owed,
    other_wordings,
    plain,
    same_debt_name,
    section_after,
)
from validations.results import Figure, Period

# The figures we look for, and the words that companies use for them. More words, which
# count only when a document uses none of these, are in pdf/wordings.py (spec 16).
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
    # The words of the line, such as "bank overdraft".
    label: str = ""
    # True for debt when its page has another line of borrowing we cannot place (spec 16).
    other_borrowing: bool = False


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


# The amounts of one row, one for each column. [] when the row holds other words, and
# None when the row is not clear.
#   text          the row after its label, such as "5   4,200,000   3,900,000"
#   column_count  how many year columns the page has here (0: no such heading)
#   notes         True when the page has a Notes column
#   hidden_note_times  how many times larger the next amount must be before a small first
#                      number is taken for a note, when no Notes column was seen
def read_row(
    text: str, column_count: int, notes: bool, hidden_note_times: int
) -> list[str] | None:
    words = text.split()
    if notes and len(words) > 1 and looks_like_note(words[0]) and parse_amount(words[0]) is None:
        # "5(a)" and "12b" can only be a note number.
        words = words[1:]
        notes = False
    amounts = split_amounts(" ".join(words))

    if len(amounts) > 0 and notes and looks_like_note(amounts[0]):
        if column_count == 0 or len(amounts) != column_count + 1:
            # "5   4,200,000" with one empty column: 5 is probably the note, not money.
            return None
        amounts = amounts[1:]
        if next_is_note_too(amounts):
            return None

    # A column of notes that we did not see: "Revenue   5   4,200,000". Never read the 5.
    if len(amounts) > 1 and next_is_note_too(amounts, hidden_note_times):
        return None
    if len(amounts) == 0 or len(amounts) == column_count:
        return amounts
    if len(amounts) == 1 and column_count == 0:
        return amounts
    # The amounts do not match the years, so this place is not clear.
    return None


# How many times larger the next amount is when the first number is probably a note.
# On a page that never says "note" we ask for more, because 12 and 150 can both be money.
NOTE_TIMES = 10
NOTE_TIMES_WITHOUT_THE_WORD = 100


# "6   4,200,000" after a note number: 6 is probably a second note, because another
# amount of the row is many times as large.
def next_is_note_too(amounts: list[str], times: int = NOTE_TIMES) -> bool:
    first = parse_amount(amounts[0])
    if first is None or first == 0 or not looks_like_note(amounts[0]):
        return False
    for text in amounts[1:]:
        amount = parse_amount(text)
        if amount is not None and abs(amount) >= times * first:
            return True
    return False


# The words to look for on one line. "Bank borrowings" counts only inside a section of
# the liabilities, because only the section says which debt it is (spec 16, R9).
def labels_on_line(name: str, page_labels: list[str], section: str | None) -> list[str]:
    if section == name:
        return page_labels + SECTION_WORDINGS
    return page_labels


# True when the line starts with one of the labels and then holds only amounts.
def is_row_of(line: str, labels: list[str]) -> bool:
    for label in labels:
        rest = line[len(label) :].split()
        if not line.startswith(label) or len(rest) == 0:
            continue
        if len(split_amounts(" ".join(rest))) > 0:
            return True
        # "Bank loans   5(a)   900   800": a note number, and then only amounts.
        if looks_like_note(rest[0]) and len(split_amounts(" ".join(rest[1:]))) > 0:
            return True
    return False


# True when a line ends with an amount. "900   -", "900   Nil", "900   800   12%" and
# "900   800 *" count too. A year at the end is not an amount.
def ends_with_amount(line: str) -> bool:
    for word in reversed(line.split()):
        word = word.strip("*")
        if parse_amount(word) is not None and YEAR.fullmatch(word) is None:
            return True
        is_filler = word in ("", "nil") or word.endswith("%") or looks_like_note(word)
        if not is_filler and LOOKS_LIKE_AMOUNT.fullmatch(word) is None:
            return False
    return False


# True when the line is an amount of borrowing that is not one of the lines we know,
# such as "Trust receipts   900,000" (spec 16, R10).
def is_other_borrowing(line: str, section: str | None) -> bool:
    if BORROWING.search(line) is None or is_not_owed(line) or line.startswith("total"):
        return False
    if not ends_with_amount(line):
        return False
    for name in DEBT_FIGURES:
        known = FIGURES[name] + OTHER_WORDINGS[name]
        if is_row_of(line, labels_on_line(name, known, section)):
            return False
    return True


# True when a line of one debt stands in the section of the other: "Long-term loan" under
# "Current liabilities". It may be the part due within a year, so neither debt is clear.
def is_in_other_section(line: str, section: str | None) -> bool:
    for name in DEBT_FIGURES:
        if section is None or name == section:
            continue
        if is_row_of(line, FIGURES[name] + OTHER_WORDINGS[name]) and ends_with_amount(line):
            return True
    return False


# True when the page shows borrowing that may belong to this debt and is not read.
def has_other_borrowing(name: str, page: PageText) -> bool:
    section = None
    for line in page.text.splitlines():
        line = plain(line)
        section = section_after(line, section)
        if is_in_other_section(line, section):
            return True
        if section is not None and section != name:
            continue
        if line != "" and is_other_borrowing(line, section):
            return True
    return False


# The page's dates. Without any, a dated heading gives the day of a balance sheet.
def with_heading_day(page_period: PagePeriod, heading: ColumnHeading | None) -> PagePeriod:
    if heading is None or heading.day is None or has_date(page_period):
        return page_period
    return replace(page_period, as_at_day=heading.day, as_at_month=heading.month)


# Find every place where one figure appears on one page. It understands three layouts:
#   A. a heading with years:          Position            2025        2024
#      and a row with a label:        Revenue        4,800,000   4,000,000
#   B. a heading with figure names:   Year       Principal due   Interest due
#      and a row for each year:       FY 2025          180,000         60,000
#   C. only a label and an amount:    Revenue        4,200,000
# statement_year is the year of the statement, so a table of future years is not mixed in.
# year_is_own is False when that year comes from another file. Then a later year is unclear:
# this file may be the newer statement.
def find_cells(
    name: str, page: PageText, statement_year: int | None = None, year_is_own: bool = True
) -> list[Cell]:
    page_labels = FIGURES[name] + other_wordings(name, page.text)
    only_year = find_only_year(page.text)
    page_period = read_page_period(page.text)
    notes = has_notes_column(page.text)
    hidden_note_times = NOTE_TIMES_WITHOUT_THE_WORD
    if MENTIONS_NOTES.search(page.text):
        hidden_note_times = NOTE_TIMES
    other_borrowing = name in DEBT_FIGURES and has_other_borrowing(name, page)
    cells = []

    # We remember the last headings, because they explain the rows below them.
    heading = None
    name_columns = []
    our_column = None
    section = None

    # A small helper, so each place below gets its period in the same way.
    # fy_label is True when the column or row was written as "FY 2025".
    def add_cell(year: int | None, amount: Decimal | None, fy_label: bool, label: str) -> None:
        dates = with_heading_day(page_period, heading)
        period = period_of_cell(name, dates, year, fy_label)
        cells.append(Cell(page, year, amount, period, label, other_borrowing))

    lines = page.text.splitlines()
    for number, original in enumerate(lines):
        line = original.strip()

        # Layout A: this line is a heading with years or dates.
        new_heading = read_column_heading(
            lines, number, page_period, statement_year, year_is_own
        )
        if new_heading is not None:
            heading = new_heading
            # "Non-current liabilities   2025   2024" is also the start of a section.
            section = section_after(plain(line), section)
            continue
        if heading is not None and heading.problem == "future" and ends_future_table(line):
            # Another table starts here, and we have not seen its years.
            heading = ColumnHeading([], problem="unclear")

        # Layout B: this line is a heading with figure names, and ours is one of them.
        columns = split_heading(line)
        position = find_column(columns, page_labels)
        if len(columns) > 1 and position is not None:
            name_columns = columns
            our_column = position
            continue

        # Layout B: this line is a row for one year, below such a heading.
        year_row = YEAR_ROW.fullmatch(line)
        if year_row and our_column is not None:
            year = int(year_row.group(1))
            amount = read_column(year_row.group(2), our_column, len(name_columns))
            add_cell(year, amount, fy_label=True, label=name_columns[our_column])
            continue

        # Layouts A and C: this line starts with one of our labels.
        line = plain(line)
        section = section_after(line, section)
        years = []
        if heading is not None:
            years = heading.years
            if heading.problem == "future":
                # A table of coming years, such as when loans must be repaid.
                continue
        for label in labels_on_line(name, page_labels, section):
            if not line.startswith(label):
                continue
            amounts = read_row(line[len(label) :], len(years), notes, hidden_note_times)
            if amounts == []:
                continue
            if amounts is None or (heading is not None and heading.problem != ""):
                add_cell(only_year, None, fy_label=False, label=label)
            elif len(years) > 0:
                # Layout A: the first amount belongs to the first year, and so on.
                for year, amount in zip(years, amounts):
                    add_cell(year, parse_amount(amount), heading.is_fy, label)
            else:
                # Layout C: exactly one amount.
                add_cell(only_year, parse_amount(amounts[0]), fy_label=False, label=label)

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


# The second year of "31 December 2024 and 2025" or "31 December 2024 and 31 December 2025".
SECOND_YEAR = re.compile(
    r"\b(?:ended|ending|as at|as of)\s+\d{1,2}(?:st|nd|rd|th)?\s+[a-z]+\.?,?\s+(20\d\d)\s+and\s+"
    r"(?:\d{1,2}(?:st|nd|rd|th)?\s+[a-z]+\.?,?\s+)?(20\d\d)\b",
    re.IGNORECASE,
)


# The years in the dates of one page: its date, and the second year of the same phrase.
def years_of_page(page: PageText) -> list[int]:
    period = read_page_period(page.text)
    years = []
    for year in (period.as_at_year, period.end_year):
        if year is not None:
            years.append(year)
    for first, second in SECOND_YEAR.findall(page.text):
        if int(first) in years:
            years.append(int(second))
    return years


# The latest year that these pages name as their date, or None.
def latest_statement_year(pages: list[PageText]) -> int | None:
    latest = None
    for page in pages:
        for year in years_of_page(page):
            if latest is None or year > latest:
                latest = year
    return latest


# The places of one document that count. The words of FIGURES come first: the other
# wordings count only when none of them is there (spec 16, R8). For debt every line
# counts, because leaving one out would make the debt look too small (R10).
def cells_that_count(name: str, cells: list[Cell]) -> list[Cell]:
    if name in DEBT_FIGURES:
        return cells
    first_choice = []
    for cell in cells:
        if cell.label in FIGURES[name]:
            first_choice.append(cell)
    if len(first_choice) > 0:
        return first_choice
    return cells


# Every place where one figure appears, in all the pages of a case.
def find_all_cells(name: str, pages: list[PageText]) -> list[Cell]:
    pages_by_document = {}
    for page in pages:
        pages_by_document.setdefault(page.document_id, []).append(page)

    case_year = latest_statement_year(pages)
    all_cells = []
    for document_pages in pages_by_document.values():
        statement_year = latest_statement_year(document_pages)
        year_is_own = statement_year is not None
        if not year_is_own:
            statement_year = case_year
        cells = []
        for page in document_pages:
            cells.extend(find_cells(name, page, statement_year, year_is_own))
        all_cells.extend(cells_that_count(name, cells))
    return all_cells


# Why a debt cannot be trusted, or None (spec 16, R10). We never add lines up, because
# one line can already hold the other.
def debt_problem(cells: list[Cell]) -> str | None:
    names_by_document = {}
    rows = set()
    for cell in cells:
        # Two "Term loan" rows on one page are two loans, also with equal amounts.
        row = (cell.page.document_id, cell.page.page_number, cell.year, cell.label)
        if row in rows and cell.label not in FIGURES["short_term_debt"] + FIGURES["long_term_debt"]:
            return f"{cell.page.place()} shows this debt on more than one line."
        rows.add(row)
        if cell.other_borrowing:
            return f"{cell.page.place()} also shows other borrowing that could not be placed."
        if cell.amount is not None and cell.amount < 0:
            return f"{cell.page.place()} shows a debt below zero."
        names = names_by_document.setdefault(cell.page.document_id, set())
        names.add(same_debt_name(cell.label))
    for names in names_by_document.values():
        if len(names) > 1:
            return f"More than one line of this debt in {list_places(cells)}."
    return None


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

    if name in DEBT_FIGURES:
        problem = debt_problem(cells)
        if problem is not None:
            return Figure(name=name, status="unclear", problem=problem)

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
