# Reads the column headings of a statement: years, dates and the Notes column (spec 16).
# No AI is used. When a heading is not clear, the amounts below it are unclear too.

import re

from pdf.periods import DATE_WORDS, MONTH_NUMBERS, PagePeriod

# A heading that ends with two or more years: "Position (AED)   2025   2024", or only years.
YEAR_HEADING = re.compile(r"(?:^|\s+)(?:FY\s*)?20\d\d(?:\s+(?:FY\s*)?20\d\d)+$", re.IGNORECASE)

# One date in a heading: "31 December 2025", "31-Dec-2025", "31.12.2025" or "31/12/2025".
WORD_DATE = r"\d{1,2}(?:st|nd|rd|th)?[\s-]+[a-z]{3,9}\.?,?[\s-]+20\d\d"
NUMBER_DATE = r"\d{1,2}[./-]\d{1,2}[./-]20\d\d"
ONE_DATE = rf"(?:{WORD_DATE}|{NUMBER_DATE})"
# A heading that ends with two or more dates.
DATE_HEADING = re.compile(rf"(?:^|\s)({ONE_DATE}(?:\s+{ONE_DATE})+)$", re.IGNORECASE)
# A day and a month, with or without a year: "30 June".
DAY_AND_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+([a-z]{3,9})\b", re.IGNORECASE)

# The first day of a range: "1 January to" or "1 January 2025 to".
RANGE_START = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?[\s-]+[a-z]{3,9}(?:\s+20\d\d)?\s+(?:to|until|through)\b",
    re.IGNORECASE,
)
# How many lines above the years may still belong to the same heading.
LINES_ABOVE_YEARS = 5

# A column of note numbers, when "Notes" stands in a column of its own.
NOTES_CELL = re.compile(r"(?:notes?|ref|reference)\.?(?:\s+no\.?)?", re.IGNORECASE)
# A page that mentions notes at all.
MENTIONS_NOTES = re.compile(r"\b(?:notes?|ref)\b", re.IGNORECASE)
# A line that starts another table or statement below a table of coming years.
NEW_TITLE = re.compile(
    r"\bstatement of\b|\bbalance sheet\b|\bincome statement\b", re.IGNORECASE
)
# Words above a table of the years in which loans must be repaid.
REPAYMENT_TABLE = re.compile(
    r"\bmaturit(?:y|ies)\b|\brepayments?\b|\brepayable\b|\bfalling due\b", re.IGNORECASE
)
# "Note" or "Notes" as a word, and what follows it on the line.
NOTE_WORD = re.compile(r"(?:^|\s)(?:notes?|ref)\b(.*)$", re.IGNORECASE)
# The words of a column heading. A line made only of these is a heading.
HEADING_WORDS = {
    "note", "notes", "aed", "usd", "us", "u.s", "uae", "u.a.e", "dirham", "dirhams", "dollar",
    "dollars", "dh", "dhs", "no", "ref", "change", "un", "re", "stated", "000", "000s", "thousand", "thousands", "million", "millions", "in", "of",
    "audited", "unaudited", "reviewed", "restated", "group", "company", "consolidated",
    "fy", "year", "years", "ended", "as", "at",
}  # fmt: skip

# A note number: "5", "12", "5.1", "3.15", "12a", "5(a)", "5,6".
NOTE_NUMBER = re.compile(r"\d{1,2}(?:\.\d{1,2}|[a-z]|\([a-z]\)|(?:[,&]\d{1,2})+)?", re.IGNORECASE)


# What a heading line says about the columns below it.
#   years    the year of each column
#   problem  "" when clear, "unclear", or "future": years after the statement's date
#   is_fy    True when the years are written as "FY 2025"
#   day, month   the day of a dated heading, such as 31 and 12
class ColumnHeading:
    def __init__(self, years: list[int], problem: str = "", is_fy: bool = False):
        self.years = years
        self.problem = problem
        self.is_fy = is_fy
        self.day: int | None = None
        self.month: int | None = None


# "31 December 2025" or "31.12.2025" becomes (31, 12, 2025). None when it is not clear.
def read_date(text: str) -> tuple[int, int, int] | None:
    parts = re.findall(r"\d+|[a-z]+", text.lower())
    # Leave out the "st" of "31st".
    parts = [part for part in parts if part not in ("st", "nd", "rd", "th")]
    if len(parts) != 3:
        return None
    day = int(parts[0])
    if parts[1].isdigit():
        month = int(parts[1])
        # "05/04/2025" can be April or May. We never guess.
        if day <= 12:
            return None
    else:
        month = MONTH_NUMBERS.get(parts[1], 0)
    if month < 1 or month > 12 or day < 1 or day > 31:
        return None
    return day, month, int(parts[2])


# The heading of dates at the end of a line, or None when there is none.
def read_date_heading(line: str, page_period: PagePeriod) -> ColumnHeading | None:
    match = DATE_HEADING.search(line)
    if match is None:
        return None
    dates = []
    for text in re.findall(ONE_DATE, match.group(1), re.IGNORECASE):
        dates.append(read_date(text))
    if None in dates:
        return ColumnHeading([], problem="unclear")

    heading = ColumnHeading([date[2] for date in dates])
    heading.day = dates[0][0]
    heading.month = dates[0][1]
    for day, month, _ in dates:
        if (day, month) != (heading.day, heading.month):
            heading.problem = "unclear"
    # The page's own dates must not say another day.
    for day, month in (
        (page_period.as_at_day, page_period.as_at_month),
        (page_period.end_day, page_period.end_month),
    ):
        if day is not None and (day, month) != (heading.day, heading.month):
            heading.problem = "unclear"
    return heading


# True when the page says its date, also without the year ("Year ended 31 December").
def has_date(page_period: PagePeriod) -> bool:
    return page_period.as_at_day is not None or page_period.end_day is not None


# Read a heading of year columns, or None when this line is not one.
#   lines, number   the lines of the page, and the position of this line in them
#   statement_year  the year of the statement, or None when no page says it
#   year_is_own     False when that year comes from another file of the case
def read_column_heading(
    lines: list[str],
    number: int,
    page_period: PagePeriod,
    statement_year: int | None,
    year_is_own: bool = True,
) -> ColumnHeading | None:
    line = lines[number].strip()
    heading = read_date_heading(line, page_period)
    if heading is None:
        match = YEAR_HEADING.search(line)
        if match is None:
            return None
        years = [int(year) for year in re.findall(r"20\d\d", match.group())]
        heading = ColumnHeading(years, is_fy="fy" in match.group().lower())
        only_years = match.start() == 0 and not heading.is_fy
        if only_years and not has_date(page_period):
            heading.problem = "unclear"
        if names_two_days(lines, number):
            heading.problem = "unclear"

    if statement_year is not None:
        later = [year for year in heading.years if year > statement_year]
        all_later = len(later) > 0 and len(later) == len(heading.years)
        if all_later and (year_is_own or is_repayment_table(lines, number)):
            heading.problem = "future"
        elif len(later) > 0:
            heading.problem = "unclear"
    return heading


# True when a line just above the years names repayments: "Maturity of loans". Without a
# date in the file, only this tells such a table from a newer statement.
def is_repayment_table(lines: list[str], number: int) -> bool:
    for line in lines[max(0, number - LINES_ABOVE_YEARS) : number + 1]:
        if REPAYMENT_TABLE.search(line):
            return True
    return False


# True when a line below a table of coming years starts something else: a date or a title.
def ends_future_table(line: str) -> bool:
    if NEW_TITLE.search(line):
        return True
    for _, word in DAY_AND_MONTH.findall(line):
        if word.lower() in MONTH_NUMBERS:
            return True
    return re.search(ONE_DATE, line, re.IGNORECASE) is not None


# True when the nearest line above that names a day names two different ones:
# "30 June   31 December". The years below then belong to different dates.
def names_two_days(lines: list[str], number: int) -> bool:
    first = max(0, number - LINES_ABOVE_YEARS)
    for position in range(number - 1, first - 1, -1):
        # In "from 1 January to 31 December 2025" only the last day counts.
        line = RANGE_START.sub(" ", lines[position])
        days = set()
        for day, word in DAY_AND_MONTH.findall(line):
            month = MONTH_NUMBERS.get(word.lower())
            if month is not None:
                days.add((int(day), month))
        if len(days) > 0:
            return len(days) > 1
    return False


# True when a line holds only words, years and dates of a column heading.
def only_heading_words(text: str) -> bool:
    text = re.sub(ONE_DATE, " ", text, flags=re.IGNORECASE)
    for word in re.findall(r"[a-z0-9.]+", text.lower()):
        word = word.strip(".")
        if word == "" or word in HEADING_WORDS or word in DATE_WORDS:
            continue
        if re.fullmatch(r"20\d\d|\d{1,2}", word) is None:
            return False
    return True


# True when "Notes" stands in a column of its own: "Notes   Dhs.   Dhs.".
def has_notes_cell(line: str) -> bool:
    cells = re.split(r"\s{2,}", line.strip())
    if len(cells) < 2:
        return False
    for cell in cells:
        if NOTES_CELL.fullmatch(cell):
            return True
    return False


# True when a text starts with a date, with or without a year: "31 December   2025".
def starts_with_date(text: str) -> bool:
    if re.match(ONE_DATE, text, re.IGNORECASE):
        return True
    match = DAY_AND_MONTH.match(text)
    return match is not None and match.group(2).lower() in MONTH_NUMBERS


# True when the page has a Notes column: "Notes" in a column of its own, followed only by
# heading words, or alone on a line of heading words. "Notes to the financial statements"
# and "Note 5. Bank facilities" are not one.
def has_notes_column(page_text: str) -> bool:
    for line in page_text.splitlines():
        if has_notes_cell(line):
            return True
        match = NOTE_WORD.search(line.strip())
        if match is None:
            continue
        rest = match.group(1).strip()
        # "Note 5" names a note. A Notes column is followed by a year or a word.
        if re.match(r"\d{1,2}(?:\D|$)", rest) and not starts_with_date(rest):
            continue
        # A sentence that ends with "the attached notes" is not a heading.
        if rest == "" and not only_heading_words(line):
            continue
        if only_heading_words(rest):
            return True
    return False


def looks_like_note(value: str) -> bool:
    return NOTE_NUMBER.fullmatch(value) is not None
