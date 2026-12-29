# Tests for statements as real companies lay them out (spec 16): Notes columns, bare and
# dated year headings, units in words, other wordings and debt by section.
# Every refusal is tested too: a figure that is not clear must never be "found".

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from agents.page_numbers import names_an_engine_value
from ai.number_check import has_unclear_unit_header, units_of
from pdf.amounts import find_currency
from pdf.figures import FIGURES, PageText, read_figure, read_figure_for_year
from pdf.reader import extract_pages
from pdf.wordings import OTHER_WORDINGS, SECTION_WORDINGS

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
YEAR = "Statement of profit or loss\nFor the year ended 31 December 2025\nAED\n"
DAY = "Statement of financial position\nAs at 31 December 2025\nAED\n"


# Read one figure from the pages of one document.
def read(name: str, *texts: str):
    return read_figure(name, document(*texts))


def document(*texts: str) -> list[PageText]:
    document_id = uuid4()
    pages = []
    for number, text in enumerate(texts, start=1):
        pages.append(PageText(document_id, "a.pdf", number, text))
    return pages


def assert_found(figure, amount: str, year: int | None = 2025):
    assert (figure.status, figure.amount, figure.year) == ("found", Decimal(amount), year), figure


def assert_unclear(figure):
    assert (figure.status, figure.amount) == ("unclear", None), figure


# ---------- Headings (R1 to R3) ----------


def test_a_heading_of_only_years():
    figure = read("revenue", YEAR + "2025   2024\nRevenue 200 100")
    assert_found(figure, "200")
    assert figure.period.end == date(2025, 12, 31)


def test_a_date_without_a_year_is_enough_for_bare_years():
    page = "Statement of profit or loss\nYear ended 31 December\nAED\n2025   2024\nRevenue 200 100"
    assert_found(read("revenue", page), "200")


def test_bare_years_without_any_date_are_unclear():
    assert_unclear(read("revenue", "AED\n2025   2024\nRevenue 200 100"))


@pytest.mark.parametrize("heading", ["2026 2027 2028", "AED 2026 2027 2028"])
def test_a_table_of_future_years_is_not_read(heading):
    balance = DAY + "Long-term loan 700"
    maturity = f"Maturity of loans\nAED\n{heading}\nLong-term loan 100 200 400"
    assert_found(read("long_term_debt", balance, maturity), "700")
    # The same when the balance sheet is another document of the case.
    pages = document(balance) + document(maturity)
    assert_found(read_figure("long_term_debt", pages), "700")
    # Without the word "maturity" these may be the years of a newer statement.
    pages = document(balance) + document(maturity.replace("Maturity of loans", "Loans"))
    assert read_figure("long_term_debt", pages).status == "unclear"


def test_a_heading_with_one_future_year_is_unclear():
    assert_unclear(read("long_term_debt", DAY + "2025   2026\nLong-term loan 100 200"))


@pytest.mark.parametrize("between", ["", "(Unaudited)   (Audited)\n", "\n"])
def test_two_different_days_above_the_years_are_unclear(between):
    page = f"As at 30 June 2025\nAED\n30 June   31 December\n{between}2025   2024\nTotal assets 9 8"
    assert_unclear(read("total_assets", page))


def test_a_sentence_with_two_days_above_the_years_is_harmless():
    page = YEAR + "From 1 January 2025 to 31 December 2025\nAED 2025 2024\nRevenue 200 100"
    assert_found(read("revenue", page), "200")


@pytest.mark.parametrize(
    "heading",
    [
        "31 December 2025   31 December 2024",
        "31 Dec 2025   31 Dec 2024",
        "31-Dec-2025   31-Dec-2024",
        "31.12.2025   31.12.2024",
        "31/12/2025   31/12/2024",
        "31st December 2025   31st December 2024",
        "Notes   31 December 2025   31 December 2024",
    ],
)
def test_dated_headings(heading):
    # The heading also gives the day of the balance sheet (R3).
    figure = read("total_assets", f"AED\n{heading}\nTotal assets 9,000 8,000")
    assert_found(figure, "9000")
    assert figure.period.end == date(2025, 12, 31)


@pytest.mark.parametrize(
    "heading",
    [
        "30 June 2025   31 December 2024",
        "05/04/2025   05/04/2024",
        "31/13/2025   31/13/2024",
        "30 June 2025   30 June 2024",  # The page says 31 December.
    ],
)
def test_dated_headings_that_are_unclear(heading):
    assert_unclear(read("total_assets", f"{DAY}{heading}\nTotal assets 9,000 8,000"))


def test_a_refused_heading_replaces_the_earlier_one():
    page = DAY + "AED 2025 2024\n30 June 2025   31 December 2024\nTotal assets 9,000 8,000"
    assert_unclear(read("total_assets", page))


def test_a_dated_heading_never_gives_the_length_of_a_period():
    page = "AED\n31 December 2025   31 December 2024\nRevenue 9,000 8,000"
    assert read("revenue", page).period.frequency is None


# ---------- The Notes column (R4, R5) ----------


@pytest.mark.parametrize("note", ["5", "12", "5.1", "3.15", "12a", "5(a)", "5,6", "5&6"])
def test_a_note_number_is_left_out(note):
    page = f"{YEAR}Notes   2025   2024\nRevenue {note} 4,200 3,900"
    assert_found(read("revenue", page), "4200")
    assert read_figure_for_year("revenue", document(page), 2024).amount == Decimal("3900")


@pytest.mark.parametrize(
    "heading", ["2025   2024\nNote", "2025 2024\nNotes AED AED", "Notes\n2025 2024"]
)
def test_notes_on_their_own_line(heading):
    assert_found(read("revenue", f"{YEAR}{heading}\nRevenue 5 4,200 3,900"), "4200")


def test_a_row_without_a_note_number():
    assert_found(read("revenue", YEAR + "Notes 2025 2024\nRevenue 4,200 3,900"), "4200")
    assert_found(read("revenue", YEAR + "Notes 2025 2024\nRevenue 5 90 95"), "90")


@pytest.mark.parametrize(
    "rows",
    [
        "Notes 2025 2024\nRevenue 5 4,200,000",  # 2025 is blank
        "Notes 2025 2024\nRevenue 3.15 4,200,000",
        "Notes 2025 2024\nRevenue 5 6 4,200,000",  # two notes, 2025 blank
        "Notes 2025 2024\nRevenue 5",
        "Notes AED\nRevenue 5",
        "Notes Audited Unaudited\nAED 2025 2024\nRevenue 5 4,200,000",
        "Notes AED (Restated)\nRevenue 5 4,200,000",
        "2025 2024\nRevenue 5 4,200 3,900",  # no Notes column: which value is the note?
    ],
)
def test_a_note_number_is_never_money(rows):
    assert_unclear(read("revenue", YEAR + rows))


@pytest.mark.parametrize(
    "line", ["Notes to the financial statements", "Note 5. Revenue", "See the attached notes"]
)
def test_sentences_about_notes_are_not_a_notes_column(line):
    assert_found(read("revenue", f"{YEAR}{line}\nAED 2025 2024\nRevenue 90 95"), "90")


# ---------- Units (R6, R7) ----------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("In thousands of AED", ("AED", 1000)),
        ("Expressed in thousands of UAE Dirhams", ("AED", 1000)),
        ("in thousands of UAE Dirhams (AED)", ("AED", 1000)),
        ('in thousands of United Arab Emirates Dirhams ("AED")', ("AED", 1000)),
        ("in thousand UAE Dirhams", ("AED", 1000)),
        ("in '000 of AED", ("AED", 1000)),
        ("AED in thousands", ("AED", 1000)),
        ("AED in '000", ("AED", 1000)),
        ("In millions of US Dollars", ("USD", 1_000_000)),
        ("USD in millions", ("USD", 1_000_000)),
        ("Amounts in UAE Dirhams", ("AED", 1)),
        ("Amounts in U.A.E. Dirhams", ("AED", 1)),
        ("Amounts in United Arab Emirates Dirhams", ("AED", 1)),
        ("Amounts in US Dollars", ("USD", 1)),
        ("Amounts in United States Dollars", ("USD", 1)),
        ("Amounts in US$", ("USD", 1)),
        ("US$'000", ("USD", 1000)),
        ("UAE Dirhams '000", ("AED", 1000)),
        # As today: the heading counts, not the sentence.
        ("AED '000\nThe company reports in UAE Dirhams.", ("AED", 1000)),
        # Not clear.
        ("In thousands of AED\nAED 2025 2024", None),
        ("In thousands of AED\nin millions of AED", None),
        ("In thousands of AED\nabout 3 million customers", None),
        ("In thousands of AED\nUSD 5", None),
        ("In thousands of AED\nSAR", None),
        ("Amounts in UAE Dirhams\nin millions of UAE Dirhams", None),
        ("Amounts in UAE Dirhams\nUSD 5", None),
        ("Amounts in UAE Dirhams\nEUR 5", None),
        ("AED\nUAE Dirhams '000", None),
        ("UAE Dirhams mn", None),
        ("US$ k", None),
        ("In thousands", None),
        ("Amounts in Dirhams", None),
    ],
)
def test_units_in_words(text, expected):
    assert find_currency(text) == expected


@pytest.mark.parametrize(
    "text, units",
    [
        ("Expressed in thousands of UAE Dirhams", ["thousand"]),
        ("in thousand UAE Dirhams", ["thousand"]),
        ("in '000 of AED", ["thousand"]),
        ("AED in '000", ["thousand"]),
        ("UAE Dirhams '000", ["thousand"]),
        ("US$'000", ["thousand"]),
        ("UAE Dirhams millions", ["million"]),
        ("in million US Dollars", ["million"]),
        ("Amounts in UAE Dirhams", []),
        ("In 2025 the company sold 1,000 units", []),
    ],
)
def test_the_answer_checks_see_the_same_units(text, units):
    assert units_of(text) == units


@pytest.mark.parametrize("text", ["UAE Dirhams mn", "US$ k", "US Dollars bn"])
def test_the_answer_checks_see_the_same_short_scales(text):
    assert has_unclear_unit_header(text)


# ---------- Other wordings (R8) ----------

ALL_WORDINGS = []
for figure_name, figure_labels in OTHER_WORDINGS.items():
    for figure_label in figure_labels:
        ALL_WORDINGS.append((figure_name, figure_label))


@pytest.mark.parametrize("name, label", ALL_WORDINGS)
def test_every_other_wording(name, label):
    assert_found(read(name, f"{YEAR}AED 2025 2024\n{label.capitalize()}   200   100"), "200")


def test_other_wordings_with_other_signs():
    assert_found(read("net_profit", YEAR + "AED 2025\nProfit / (loss) for the year (50)"), "-50")
    assert_found(read("total_equity", DAY + "AED 2025\nTotal shareholders’ equity 50"), "50")


def test_the_usual_wording_comes_first_in_one_document():
    page = YEAR + "AED 2025\nRevenue 100"
    note = YEAR + "AED 2025\nSales 40"
    assert_found(read("revenue", page, note), "100")
    # Two files that disagree are still reported.
    assert_unclear(read_figure("revenue", document(page) + document(note)))


def test_sales_in_a_note_are_not_the_revenue():
    page = "Related party transactions\nYear ended 31 December 2025\nAED 2025\nSales 120"
    assert read("revenue", page).status == "missing"


def test_shareholders_equity_is_not_total_equity_with_other_owners():
    page = DAY + "AED 2025\nTotal shareholders' equity 900\nNon-controlling interests 100"
    assert read("total_equity", page).status == "missing"


@pytest.mark.parametrize(
    "name, line",
    [
        ("trade_receivables", "Trade and other receivables 900"),
        ("revenue", "Revenue from contracts with customers 900"),
        ("maintenance_spending", "Purchase of property, plant and equipment 900"),
        ("interest_paid", "Finance costs 900"),
        ("net_profit", "Loss for the year 900"),
        ("operating_cash_flow", "Net cash used in operating activities 900"),
    ],
)
def test_wordings_left_out_on_purpose(name, line):
    assert read(name, YEAR + "AED 2025\n" + line).status == "missing"


# ---------- Debt (R9, R10) ----------


@pytest.mark.parametrize("label", SECTION_WORDINGS)
def test_the_section_says_which_debt_it_is(label):
    page = (
        f"{DAY}AED 2025 2024\nNon-current liabilities\n\n{label.capitalize()} 700 800\n\n"
        f"Current liabilities\nTrade payables 50 40\n{label.capitalize()} 180 170\n"
        "Total current liabilities 230 210"
    )
    assert_found(read("long_term_debt", page), "700")
    assert_found(read("short_term_debt", page), "180")


@pytest.mark.parametrize(
    "end",
    [
        "Total current liabilities 600",
        "Net current assets 5",
        "Equity",
        "Long-term liabilities (note 12)",
        "Non-current liabilities 2025 2024",
    ],
)
def test_a_section_ends(end):
    page = f"{DAY}AED 2025\nCurrent liabilities\nTrade payables 420\n{end}\nTerm loan 700"
    assert read("short_term_debt", page).status != "found"


def test_borrowings_outside_a_section_are_not_read():
    assert read("short_term_debt", DAY + "AED 2025\nBank borrowings 900").status == "missing"


@pytest.mark.parametrize("amount", ["100", "80"])
def test_two_lines_of_one_debt_are_unclear(amount):
    page = f"{DAY}AED 2025\nShort-term loan 100\nBank overdraft {amount}"
    figure = read("short_term_debt", page)
    assert_unclear(figure)
    assert "More than one line" in figure.problem
    # Also on two pages of the same document.
    assert_unclear(
        read("short_term_debt", DAY + "Short-term loan 100", f"{DAY}Bank overdraft {amount}")
    )


def test_two_ways_to_write_one_line_are_the_same_line():
    pages = (DAY + "AED 2025\nShort-term loan 100", DAY + "AED 2025\nShort term loans 100")
    assert_found(read("short_term_debt", *pages), "100")


@pytest.mark.parametrize(
    "line",
    [
        "Trust receipts 900",
        "Due to banks 900",
        "Murabaha payable 900",
        "Islamic financing 900",
        "Bills discounted 900",
        "Sukuk 900",
        "Loan from a shareholder 900",
        "Current portion of long-term debt 900",
        "Bank borrowings 900",
    ],
)
def test_borrowing_that_cannot_be_placed_makes_the_debt_unclear(line):
    figure = read("short_term_debt", f"{DAY}AED 2025\nBank overdraft 50\n{line}")
    assert_unclear(figure)
    assert "other borrowing" in figure.problem


@pytest.mark.parametrize(
    "line",
    [
        "Repayment of borrowings (900)",
        "Proceeds from loans 900",
        "Interest on loans 900",
        "Loans to related parties 900",
        "Net cash used in financing activities (900)",
        "Total borrowings 900",
        "Long-term loan 900",
        "The bank facility is a loan of 2025",
        "Trust receipts -",
    ],
)
def test_other_lines_do_not_make_the_debt_unclear(line):
    assert_found(read("short_term_debt", f"{DAY}AED 2025\nShort-term loan 50\n{line}"), "50")


def test_borrowing_in_the_other_section_does_not_count():
    page = (
        f"{DAY}AED 2025\nNon-current liabilities\nSukuk 900\nTotal non-current liabilities 900\n"
        "Current liabilities\nBank overdraft 50"
    )
    assert_found(read("short_term_debt", page), "50")


def test_debt_below_zero_is_unclear():
    page = YEAR + "AED 2025\nCash and bank balances 310\nBank overdrafts (50)"
    assert_unclear(read("short_term_debt", page))


# ---------- Dates (R11) ----------


@pytest.mark.parametrize(
    "line",
    ["As at 31 Dec 2025", "As at 31 Dec. 2025", "At 31 December 2025", "As of 31 December 2025"],
)
def test_the_day_of_a_balance_sheet(line):
    figure = read("total_assets", f"{line}\nAED 2025 2024\nTotal assets 9 8")
    assert figure.period.end == date(2025, 12, 31)


def test_short_september():
    figure = read("total_assets", "As at 30 Sept 2025\nAED 2025 2024\nTotal assets 9 8")
    assert figure.period.end == date(2025, 9, 30)


def test_two_different_at_lines_give_no_day():
    page = "At 1 January 2025\nAED\nTotal assets 9\nAt 31 December 2025"
    assert read("total_assets", page).period.end is None


def test_years_ended_is_a_full_year_and_half_years_ended_is_not():
    rows = "AED 2025 2024\nRevenue 9 8"
    full = read("revenue", f"For the years ended 31 December 2025 and 2024\n{rows}")
    assert full.period.frequency == "annual"
    for words in ("half-years", "half years"):
        half = read("revenue", f"For the {words} ended 30 June 2025 and 2024\n{rows}")
        assert half.period.frequency != "annual"


# ---------- The other parts (R13, R14) ----------


def test_the_annual_report_sample_equals_the_simple_sample():
    report = document(*extract_pages((SAMPLES / "dubai-star-annual-report-2025.pdf").read_bytes()))
    simple = document(*extract_pages((SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()))
    for name in FIGURES:
        expected = read_figure(name, simple)
        figure = read_figure(name, report)
        assert (figure.status, figure.amount) == ("found", expected.amount), name
        # Both files in one case agree.
        assert read_figure(name, report + simple).status == "found", name


@pytest.mark.parametrize(
    "line",
    ["Bank overdraft rose 46%", "Trade debtors fell 12%", "Maintenance capex is 5% higher"],
)
def test_new_wordings_are_engine_figures_for_the_memo(line):
    assert names_an_engine_value(line)


def test_a_long_page_is_read_quickly():
    # Thousands of lines and long runs of spaces must not slow the reader down.
    page = YEAR + "2025   2024\n" * 3000 + "Bank loan 5\n" * 5000
    page += " 1 " * 3000 + "\n" + "a" + " " * 3000 + "b"
    assert read("revenue", page).status == "missing"


# --- What the independent check of the code found (V1 to V10) ---


# The note number must never be read as money, however the heading is written.
@pytest.mark.parametrize(
    "heading",
    [
        "Notes   31 December   31 December\n2025   2024",
        "2025   2024\nNotes   Dhs.   Dhs.",
        "2025   2024\nNotes Dh Dh",
        "2025   2024\nNote no. AED AED",
        "2025   2024\nRef AED AED",
        "2025   2024\nNotes   (Re-stated)",
        "2025   2024\nNotes AED’000 AED’000 Change",
        "2025   2024",
    ],
)
def test_a_note_number_beside_an_empty_column_is_never_money(heading):
    figure = read("revenue", YEAR + heading + "\nRevenue   5   4,200,000\n")
    assert figure.status == "unclear"


def test_a_notes_heading_with_days_is_read():
    heading = "Notes   31 December   31 December\n2025   2024\n"
    figure = read("revenue", YEAR + heading + "Revenue   5   4,200,000   3,900,000\n")
    assert (figure.status, figure.amount, figure.year) == ("found", Decimal("4200000"), 2025)


# In millions 12 and 150 can both be money, when the page never says "note".
def test_a_small_amount_beside_a_larger_one_is_still_read():
    page = DAY.replace("AED", "AED millions") + "2025   2024\nShort-term loan   12   150\n"
    assert read("short_term_debt", page).amount == Decimal("12000000")


@pytest.mark.parametrize(
    "heading",
    [
        "Period ended 30 June   Year ended 31 December\n2025   2024",
        "30 June   31 December\nDhs.   Dhs.\n2025   2024",
        "30 June   31 December\n(un-audited)   (audited)\n2025   2024",
    ],
)
def test_two_days_above_the_years_are_unclear(heading):
    page = "Income statement (AED)\n" + heading + "\nRevenue   100   200\n"
    assert read("revenue", page).status == "unclear"


def test_a_range_of_days_is_one_period():
    page = "Income statement\nFrom 1 January to 31 December 2025\nAED   2025   2024\n"
    assert read("revenue", page + "Revenue   100   90\n").amount == Decimal("100")


@pytest.mark.parametrize(
    "line",
    [
        "Interest bearing loans   900   800",
        "Interest free loan from shareholder   900   800",
        "Profit bearing loans   900   800",
        "Trust receipts   900   -",
        "Trust receipts   900   Nil",
        "Trust receipts   900   800   12%",
        "Trust receipts   900   800 *",
        "Term loan 2 from a bank   900   800",
        "Islamic finance payable   900   800",
        "Wakala payable   900   800",
        "Tawarruq facility   900   800",
        "Bank facilities   900   800",
        "Revolving credit   900   800",
        "Commercial paper   900   800",
        "Bills discounting   900   800",
        "Discounted bills   900   800",
        "Cheques discounted   900   800",
    ],
)
def test_other_borrowing_makes_the_debt_unclear(line):
    page = DAY + "2025   2024\nCurrent liabilities\nBank overdraft   50   40\n" + line + "\n"
    assert read("short_term_debt", page).status == "unclear"


@pytest.mark.parametrize(
    "line",
    [
        "Interest on bank loans   9   8",
        "Finance costs on borrowings   9   8",
        "Interest bearing deposits   9   8",
        "Islamic finance income   9   8",
        "The bank loan of 500 is repaid in 2027",
    ],
)
def test_a_line_that_is_not_owed_leaves_the_debt(line):
    page = DAY + "2025   2024\nCurrent liabilities\nBank overdraft   50   40\n" + line + "\n"
    assert read("short_term_debt", page).amount == Decimal("50")


def test_two_loans_with_one_name_and_one_amount_are_unclear():
    page = DAY + "Notes   2025   2024\nNon-current liabilities\n"
    page += "Term loan   1   500   400\nTerm loan   2   500   300\n"
    assert read("long_term_debt", page).status == "unclear"


@pytest.mark.parametrize(
    "line",
    [
        "Noncurrent liabilities   5   5",
        "Non–current liabilities   5   5",
        "Non-current assets   2025   2024",
        "Non-current assets   5   5",
    ],
)
def test_a_new_section_ends_the_current_liabilities(line):
    page = DAY + "2025   2024\nCurrent liabilities\n" + line + "\nBank borrowings   700   880\n"
    assert read("short_term_debt", page).status != "found"


# The answer check must know every unit that the reader accepts (R7).
@pytest.mark.parametrize(
    "header, unit",
    [
        ("AED in thousand", "thousand"),
        ("in thousand of AED", "thousand"),
        ("in '000 AED", "thousand"),
        ("in 000 AED", "thousand"),
        ("AED in million", "million"),
        ("AED, in million", "million"),
        ("in million of UAE Dirhams", "million"),
    ],
)
def test_the_answer_check_knows_the_units_of_the_reader(header, unit):
    assert find_currency(header) is not None
    assert units_of(header) == [unit]


@pytest.mark.parametrize(
    "words",
    ["Saudi Riyals", "Omani Rials", "Euro", "Bahraini Dinars", "Egyptian Pounds", "Rupees", "€"],
)
def test_another_currency_in_words_is_unclear(words):
    text = f"All amounts in {words}\nThe parent reports in US Dollars"
    assert find_currency(text) is None


@pytest.mark.parametrize("text", ["in billions of AED", "in billions of UAE Dirhams"])
def test_billions_are_unclear(text):
    assert find_currency(text) is None


def test_a_note_about_a_sold_part_is_not_the_revenue():
    page = "Discontinued operations\nStatement of profit or loss\nYear ended 31 December 2025\n"
    assert read("revenue", page + "AED   2025   2024\nSales   50   40\n").status == "missing"


# --- What the code review found ---


# A file without its own full date may be the newer statement.
@pytest.mark.parametrize("heading", ["AED 2025 2024", "AED FY 2025 FY 2024"])
def test_a_newer_file_without_a_date_is_never_dropped(heading):
    old = document("Income statement\nYear ended 31 December 2023\nAED\nRevenue   100\n")
    new = document(f"Income statement\nYear ended 31 December\n{heading}\nRevenue   300   200\n")
    assert read_figure("revenue", old + new).status == "unclear"


def test_a_page_that_mentions_notes_anywhere_is_read_with_care():
    page = "Year ended 31 December 2025\nAED\nSee the attached notes to the accounts\n"
    page += "AED 2025 2024\nRevenue   25   900\nCost   1   2\n"
    assert read("revenue", page).status == "unclear"


@pytest.mark.parametrize(
    "line",
    [
        "Bank loans secured by a charge over property   900",
        "Term loan net of arrangement costs   900",
        "Invoice discounting   900",
        "Short-term finance   900",
        "Factoring   900",
        "Musharaka   900",
        "Mudaraba   900",
        "Hire purchase   900",
        "Islamic facilities   900",
        "Long-term loan   900",
    ],
)
def test_more_borrowing_that_makes_the_debt_unclear(line):
    page = "As at 31 December 2025\nAED\nCurrent liabilities\nBank overdraft   50\n" + line
    assert read("short_term_debt", page).status == "unclear"


@pytest.mark.parametrize("line", ["Loan arrangement costs   9", "Bank facility charges   9"])
def test_a_cost_of_a_loan_is_not_borrowing(line):
    page = "As at 31 December 2025\nAED\nCurrent liabilities\nBank overdraft   50\n" + line
    assert read("short_term_debt", page).amount == Decimal("50")


def test_a_long_term_loan_under_current_liabilities_is_unclear():
    page = "As at 31 December 2025\nAED\nCurrent liabilities\nLong-term loans   180\n"
    assert read("long_term_debt", page).status == "unclear"


def test_a_table_of_coming_years_ends_at_the_next_date():
    first = "As at 31 December 2025\nAED\nLong-term loan   700\n"
    second = "Maturity\nAED 2026 2027\nLong-term loan   100   200\n"
    second += "As at 31 December 2025\nLong-term loan   900\n"
    assert read("long_term_debt", first, second).status == "unclear"


@pytest.mark.parametrize(
    "words",
    [wording for wordings in OTHER_WORDINGS.values() for wording in wordings],
)
def test_no_percentage_is_written_beside_any_wording(words):
    assert names_an_engine_value(f"{words} 12%")


@pytest.mark.parametrize(
    "years", ["31 December 2024 and 2025", "31 December 2024 and 31 December 2025"]
)
def test_a_title_with_the_older_year_first_is_read(years):
    page = f"Income statement\nFor the year ended {years}\nAED 2024 2025\nRevenue   100   200\n"
    figure = read("revenue", page)
    assert (figure.amount, figure.year) == (Decimal("200"), 2025)
    page = f"As at {years}\nAED 2024 2025\nTotal assets   100   200\n"
    assert read("total_assets", page).amount == Decimal("200")
