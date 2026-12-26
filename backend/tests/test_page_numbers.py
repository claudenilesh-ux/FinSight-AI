"""Numbers in a copied risk line (Gemini retests, 2026-12-25): "More than 60 days past due"
reached the memo as "More than days past due", and "owe 46% of" as "owe % of"."""

import time
import uuid

import pytest

from agents.claims import (
    check_section,
    page_number_problems,
    risks_in_words,
)
from agents.page_numbers import in_words, number_name, percentage_name
from test_claims import make_facts

DOCUMENT = uuid.UUID("11111111-1111-1111-1111-111111111111")
PAGE = "Aging of receivables\nMore than 60 days past due 75,000\nLeased for 5 years."
PAGES = {(DOCUMENT, 1): PAGE}


def claim(template: str) -> dict:
    return {"template": template, "citations": [{"document_id": str(DOCUMENT), "page": 1}]}


@pytest.mark.parametrize(
    "line, page, expected",
    [
        ("More than 60 days past due 75,000", PAGE, "More than sixty days past due 75,000"),
        ("60 days past due", PAGE, "Sixty days past due"),
        ("Leased for 5 years.", PAGE, "Leased for five years."),
        ("A 60-day delay", "A 60-day delay", "A sixty-day delay"),
        # The page gives another number: the model's own number gets no help.
        ("More than 90 days past due", PAGE, "More than 90 days past due"),
        ("Paid in 45 days", "Paid in 45 days", "Paid in forty-five days"),
        ("Paid in 180 days", "Paid in 180 days", "Paid in one hundred and eighty days"),
        # A part of a number and half of a range stay as they are.
        ("Paid in 2.5 years", "Paid in 2.5 years", "Paid in 2.5 years"),
        ("Paid in 1,060 days", "Paid in 1,060 days", "Paid in 1,060 days"),
        ("Paid in 30 to 60 days", "Paid in 30 to 60 days", "Paid in 30 to 60 days"),
        ("Paid in 30-60 days", "Paid in 30-60 days", "Paid in 30-60 days"),
        ("A fee per 30 days", "A fee per 30 days", "A fee per thirty days"),
        # The page gives this number, but for another line.
        ("More than 5 days past due", PAGE, "More than 5 days past due"),
        ("After twelve (12) months", "After twelve (12) months", "After twelve (12) months"),
        ("They owe 46% of it.", "They owe 46% of it.", "They owe forty-six percent of it."),
        ("Interest of 7.5% a year", "Interest of 7.5% a year", "Interest of seven point five percent a year"),
        ("Interest of 7.05 per cent", "Interest of 7.05 per cent", "Interest of seven point zero five per cent"),
        ("Owes 100%", "Owes 100%", "Owes one hundred percent"),
        ("46% is owed", "46% is owed", "Forty-six percent is owed"),
        # Another percentage than the page's, a negative one, a range and one above 100.
        ("They owe 64% of it.", "They owe 46% of it.", "They owe 64% of it."),
        ("Sales grew -5% then", "Sales grew -5% then", "Sales grew -5% then"),
        ("Sales grew (5%) then", "Sales grew (5%) then", "Sales grew (5%) then"),
        ("Owes 30-60%", "Owes 30-60%", "Owes 30-60%"),
        ("Sales grew 250%", "Sales grew 250%", "Sales grew 250%"),
        # The second review of PR 54: brackets, list marks, two units, two rows.
        ("Terms (30 days) were extended", "Terms (30 days) were extended", "Terms (thirty days) were extended"),
        ("60 days past due", "In stock 75,000\n60 days past due", "Sixty days past due"),
        ("46% is owed", "A list\n- 46% is owed", "Forty-six percent is owed"),
        ("Due in 30 days and 5% is kept", "Due in 30 days and 5% is kept", "Due in thirty days and five percent is kept"),
        ("Paid in 60 days. 10% is late", "Paid in 60 days. 10% is late", "Paid in sixty days. ten percent is late"),
        ("Owes 5%-10% of it", "Owes 5%-10% of it", "Owes 5%-10% of it"),
        ("Owes 5% to 10% of it", "Owes 5% to 10% of it", "Owes 5% to 10% of it"),
        ("It fell - 5% then", "It fell - 5% then", "It fell - 5% then"),
        # Ratio values come from the engine only (hard rule 2).
        ("Net profit margin is 25%.", "Net profit margin is 25%.", "Net profit margin is 25%."),
        ("Gearing is 25%.", "Gearing is 25%.", "Gearing is 25%."),
        ("Revenue fell by 25%.", "Revenue fell by 25%.", "Revenue fell by 25%."),
        ("Net profit fell 25%.", "Net profit fell 25%.", "Net profit fell 25%."),
        # Multiples are never written.
        ("At least 2 times", "At least 2 times", "At least 2 times"),
    ],
)
def test_a_number_of_the_page_is_written_in_words(line, page, expected):
    assert in_words(line, page) == expected


@pytest.mark.parametrize(
    "number, name",
    [
        (0, "zero"),
        (12, "twelve"),
        (20, "twenty"),
        (46, "forty-six"),
        (100, "one hundred"),
        (365, "three hundred and sixty-five"),
        (999, "nine hundred and ninety-nine"),
    ],
)
def test_the_name_of_a_number(number, name):
    assert number_name(number) == name


@pytest.mark.parametrize("text", ["101", "100.5", "1,000", "7.555", "1000"])
def test_a_percentage_without_a_name(text):
    assert percentage_name(text) is None


# All checks of the section, for a claim that cites PAGE.
def section_problems(template: str, page: str, source: str = "agent") -> list[str]:
    facts = make_facts()
    facts.allowed_pages = {(DOCUMENT, 1): page}
    return check_section("document_findings", [claim(template)], facts, source)


# An amount goes together with its "of" (Gemini rerun, 2026-12-26), unless the rest of
# the line would mean nothing or something else.
@pytest.mark.parametrize(
    "line, expected",
    [
        (
            "Bank guarantees of AED 75,000 were issued to suppliers.",
            "Bank guarantees were issued to suppliers.",
        ),
        ("An allowance of AED 35,000 was made.", "An allowance was made."),
        ("A line of AED 500", "A line"),
        ("A line of 500,000 AED from the bank", "A line from the bank"),
        ("A line of AED 2.5 million from the bank", "A line from the bank"),
        ("Stock worth USD 40,000, all pledged", "Stock, all pledged"),
        ("A line of AED 5,000 and a guarantee for AED 7,000.", "A line and a guarantee."),
        ("A loan of AED 5,000, 60 days past due", "A loan, sixty days past due"),
        ("Fines in excess of AED 5,000 are due", "Fines in excess of AED 5,000 are due"),
        ("Fines of AED 5,000 to AED 9,000 are due", "Fines of AED 5,000 to AED 9,000 are due"),
        ("Fines of AED 5,000 or 9,000 are due", "Fines of AED 5,000 or 9,000 are due"),
        ("Fines of AED 5,000 each are due", "Fines of AED 5,000 each are due"),
        ("The fine is AED 5,000", "The fine is AED 5,000"),
        # The PR 57 review: what is left would mean nothing.
        ("The guarantee is for AED 75,000.", "The guarantee is for AED 75,000."),
        ("The stock is worth AED 75,000.", "The stock is worth AED 75,000."),
        ("Guarantees in the amount of AED 75,000 were issued", "Guarantees in the amount of AED 75,000 were issued"),
        ("Stock to the value of AED 5,000 is pledged", "Stock to the value of AED 5,000 is pledged"),
        ("An overdue balance of AED 50,000 or more", "An overdue balance of AED 50,000 or more"),
        ("Balances of AED 50,000 and above are overdue", "Balances of AED 50,000 and above are overdue"),
        ("Rent of AED 5,000 a month is unpaid", "Rent of AED 5,000 a month is unpaid"),
        ("Rent of AED 5,000/month is unpaid", "Rent of AED 5,000/month is unpaid"),
        ("Fines of AED 5,000, AED 6,000 and AED 7,000 are due", "Fines of AED 5,000, AED 6,000 and AED 7,000 are due"),
        ("The supplier sued for AED 5,000.", "The supplier sued for AED 5,000."),
        ("Fines of AED 5,000 and 7,000 are due", "Fines of AED 5,000 and 7,000 are due"),
        ("Fines of AED 5,000 per van are due", "Fines of AED 5,000 per van are due"),
        ("A fleet of 12 vans", "A fleet of 12 vans"),
    ],
)
def test_an_amount_goes_with_the_word_before_it(line, expected):
    page = "Note 6\n" + line
    assert in_words(line, page) == expected
    if expected.isascii() and not any(letter.isdigit() for letter in expected):
        assert section_problems(expected, page) == []
        assert page_number_problems([claim(expected)], {(DOCUMENT, 1): page}) == []


# The exact line of dubai-star-notes-2025.pdf, page 4: no Gemini run has quoted it since.
def test_the_bank_guarantees_line_of_case_a():
    line = "Bank guarantees of AED 75,000 were issued to suppliers on behalf of the company."
    pages = {(DOCUMENT, 1): line}
    written = "Bank guarantees were issued to suppliers on behalf of the company."
    assert risks_in_words([claim(line)], pages) == [claim(written)]
    assert page_number_problems([claim(written)], pages) == []
    cut = "Bank guarantees of were issued to suppliers on behalf of the company."
    assert "leaves out a number" in page_number_problems([claim(cut)], pages)[0]


# Python fills in the amount, so nothing was cut (PR 57 review).
def test_a_placeholder_after_of_is_no_lost_amount():
    pages = {(DOCUMENT, 1): "Trade receivables of AED 500,000 are pledged to the bank."}
    written = "Trade receivables of {figure:trade_receivables} are pledged to the bank."
    assert page_number_problems([claim(written)], pages) == []


def test_an_amount_of_a_line_that_is_not_on_the_page_stays():
    line = "Bank guarantees of AED 95,000 were issued."
    assert in_words(line, "Bank guarantees of AED 75,000 were issued.") == line


# Whatever Python writes, the number word check accepts, for a run and for a person who
# edits or approves the memo; and the critic finds nothing.
@pytest.mark.parametrize("number", list(range(0, 121)) + [180, 365, 999])
def test_every_number_python_writes_passes_the_checks(number):
    page = f"Paid after {number} days, and"
    if number <= 100:
        page = page + f" they owe {number}% of the balance."
    line = in_words(page, page)
    assert "0" not in line and "%" not in line
    assert section_problems(line, page) == []
    assert section_problems(line, page, "person") == []
    assert page_number_problems([claim(line)], {(DOCUMENT, 1): page}) == []


@pytest.mark.parametrize(
    "template, page",
    [
        # Not the page's number, not on the page at all, and a planted ratio value.
        ("They owe forty-seven percent of the balance.", "They owe 46% of the balance."),
        ("They owe six percent of the balance.", "They owe 46% of the balance."),
        ("They owe five percent of the balance.", "They owe the balance."),
        ("The net profit margin is twenty-five percent.", "The net profit margin is 25%."),
        ("Gearing is twenty-five percent.", "Gearing is 25%."),
        ("Revenue fell by twenty-five percent.", "Revenue fell by 25%."),
        # The PR 54 review: other names of the engine's values, a ratio value or an
        # amount before a time unit, another customer's percentage, a part of a range.
        ("Profit for the year fell by twenty-five percent.", "Profit for the year fell by 25%."),
        ("Gross margin was twenty-five percent.", "Gross margin was 25%."),
        ("Short-term loan rose twenty-five percent.", "Short-term loan rose 25%."),
        (
            "Debt service coverage was four point seven five last year.",
            "Debt service coverage was four point seven five last year.",
        ),
        ("Rent is AED two million a year.", "Rent is AED two million a year."),
        (
            "Customer A owes twelve percent of the balance",
            "Customer A owes 46% of the balance. Customer B owes 12% of the balance.",
        ),
        ("Interest of five percent", "Interest of 5%-10% a year"),
        ("Interest of five percent", "Interest of 5% to 10% a year"),
        ("Interest of five percent", "Interest of five percent to ten percent a year"),
        ("Customer A owes twelve percent", "Customer A owes 46%, or 5. Customer B owes 12%"),
        ("The rate changed five percent in winter", "The rate changed - 5% in winter"),
        ("It covers two times the balance.", "It covers 2 times the balance."),
        # One checked percentage does not let another number through.
        ("They owe ten percent and AED five million.", "They owe 10% and AED five million."),
    ],
)
def test_other_number_words_are_still_refused(template, page):
    for source in ["agent", "person"]:
        problems = section_problems(template, page, source)
        assert any_with(problems, "has a number word"), problems


def any_with(problems: list[str], words: str) -> bool:
    for problem in problems:
        if words in problem:
            return True
    return False


def test_the_risks_keep_their_citations_and_the_originals_stay():
    original = claim("More than 60 days past due 75,000")
    changed = risks_in_words([original], PAGES)
    assert changed == [claim("More than sixty days past due 75,000")]
    assert original["template"] == "More than 60 days past due 75,000"


@pytest.mark.parametrize(
    "template, words",
    [
        ("More than days past due", "leaves out a number of its cited page"),
        ("More than ninety days past due", "gives a number that its cited pages do not"),
    ],
)
def test_the_critic_refuses_a_lost_or_changed_number(template, words):
    problems = page_number_problems([claim("Leased for five years."), claim(template)], PAGES)
    assert len(problems) == 1
    assert problems[0].startswith("claim 2 " + words)


@pytest.mark.parametrize("template", ["More than sixty days past due", "Past due", "Aging of receivables"])
def test_the_critic_accepts_the_right_number_or_none(template):
    assert page_number_problems([claim(template)], PAGES) == []


# "within days" is what this page itself says.
def test_words_of_the_page_itself_are_fine():
    pages = {(DOCUMENT, 1): "Paid within days. Others paid within 60 days."}
    assert page_number_problems([claim("Paid within days.")], pages) == []


# Contracts often write a number twice.
def test_a_number_given_twice_counts_once():
    pages = {(DOCUMENT, 1): "The lease ends after twelve (12) months."}
    assert page_number_problems([claim("The lease ends after twelve months.")], pages) == []


# The findings of the PR 53 review: other forms of a lost number.
@pytest.mark.parametrize(
    "line, written",
    [
        ("Overdue by 31-60 days", "Overdue by days"),
        ("Overdue by 30 to 60 days", "Overdue by days"),
        ("Overdue by 90+ days", "Overdue by days"),
        ("Overdue by sixty (60) days", "Overdue by days"),
        ("Overdue by sixty days", "Overdue by days"),
        ("45 days past due", "Days past due"),
        ("A fee per 30 days", "A fee per days"),
        # The Gemini rerun of PR 53.
        ("The five largest customers owe 46% of the amounts", "The five largest customers owe % of the amounts"),
        ("One contractor accounts for 18% of that balance.", "One contractor accounts for % of that balance."),
        ("Owes 46 percent of it", "Owes percent of it"),
        ("A credit line of AED 500,000 from the bank", "A credit line of AED from the bank"),
        ("Cover of at least 1.25 times, tested yearly", "Cover of at least times, tested yearly"),
        # The Gemini rerun of PR 56: the currency was left out too.
        ("Guarantees of AED 75,000 were issued", "Guarantees of were issued"),
        ("Guarantees of 75,000 were issued", "Guarantees of were issued"),
        ("The bank gave guarantees of AED 75,000.", "The bank gave guarantees of."),
        ("Fines in excess of AED 5,000 are due", "Fines in excess of are due"),
    ],
)
def test_each_form_of_a_lost_number_is_refused(line, written):
    problems = page_number_problems([claim(written)], {(DOCUMENT, 1): line})
    assert len(problems) == 1
    assert "leaves out a number" in problems[0]


# A number the page does not give in this phrase.
@pytest.mark.parametrize(
    "line, written",
    [
        ("More than 60 days past due", "More than hundred days past due"),
        ("Overdue for 60 days", "Overdue for ninety calendar days"),
        ("Overdue for sixty-five days", "Overdue for five days"),
        ("Sixty-five days late", "Five days late"),
        ("30 to 60 days past due", "Sixty days past due"),
        ("30-60 days past due", "Sixty days past due"),
        ("They owe 46% of it", "They owe forty-seven percent of it"),
        ("They owe 46% of it", "They owe six percent of it"),
        ("Paid within 60 days. More than 30 days past due", "Sixty days past due"),
    ],
)
def test_each_form_of_a_changed_number_is_refused(line, written):
    problems = page_number_problems([claim(written)], {(DOCUMENT, 1): line})
    assert len(problems) == 1
    assert "gives a number" in problems[0]


@pytest.mark.parametrize(
    "line, written",
    [
        ("Overdue for 60 calendar days", "Overdue for calendar"),
        ("The line is tested once a year.", "The line is tested each year."),
        ("The company met this covenant at the year end.", "Year end covenant met"),
        ("Leased for five years.", "Leased for five years."),
        ("A credit line of AED 500,000 from the bank", "A credit line from the bank"),
        ("Guarantees of AED 5,000 on behalf of the company", "Guarantees of the company"),
        ("Guarantees of the owner. Guarantees of AED 5", "Guarantees of the owner"),
        ("The position as of 2025 was good", "The position as of was good"),
        ("Presented in AED. Sales in AED 5", "Presented in AED."),
        ("They owe 46% of it", "They owe forty-six percent of it"),
        ("More than 60 days past due 75,000", "Receivables past due more than sixty days"),
    ],
)
def test_harmless_words_about_time_pass(line, written):
    assert page_number_problems([claim(written)], {(DOCUMENT, 1): line}) == []


# An aging table: each line's own number passes, whichever line comes first.
def test_every_line_of_an_aging_table_may_be_quoted():
    page = "More than 30 days past due 5\nMore than 60 days past due 75,000\nMore than 90 days past due 10"
    pages = {(DOCUMENT, 1): page}
    assert in_words("More than 90 days past due 75,000", page) == "More than 90 days past due 75,000"
    for name in ["thirty", "sixty", "ninety"]:
        assert page_number_problems([claim(f"More than {name} days past due")], pages) == []


# The PR 54 review: Python refuses to read more than 4,300 digits as one number.
@pytest.mark.parametrize("ending", [" days", "%", ")", "% (" + "9" * 5000 + "%)"])
def test_a_very_long_number_on_the_page_is_no_error(ending):
    page = "They wait. Ref (" + "9" * 5000 + ending
    assert section_problems("They wait.", page) == []
    assert in_words("They wait.", page) == "They wait."
    assert page_number_problems([claim("They wait.")], {(DOCUMENT, 1): page}) == []


# Among them the usual form of a contract: the number twice, with its unit.
@pytest.mark.parametrize(
    "template, page",
    [
        ("The deposit is ten percent of the price", "The deposit is ten percent (10%) of the price"),
        ("Paid after forty-five days at most", "Paid after forty-five days (45 days) at most"),
        ("Paid after forty-five days at most", "Paid after forty-five (45) days at most"),
        # Another number of the line, which the writer must leave out.
        ("The largest customers owe forty-six percent of it", "The 5 largest customers owe 46% of it"),
        ("It keeps and charges three percent a year", "It keeps AED 5,000 and charges 3% a year"),
        ("Sixty days past due", "In stock 75,000\n60 days past due 10"),
        ("Terms (thirty days) were extended", "Terms (30 days) were extended"),
    ],
)
def test_a_correct_copy_passes_every_check(template, page):
    assert section_problems(template, page) == []
    assert page_number_problems([claim(template)], {(DOCUMENT, 1): page}) == []


# A year or a heading after a currency is no lost amount.
@pytest.mark.parametrize("page", ["All amounts in AED\n2025 2024", "All amounts in AED 2025", "All amounts in AED 000"])
def test_a_currency_heading_is_no_lost_amount(page):
    assert page_number_problems([claim("All amounts in AED")], {(DOCUMENT, 1): page}) == []


# A page made to be slow: every number once looked ahead to the end of the page.
def test_a_page_full_of_numbers_is_checked_quickly():
    page = "5 " * 50000 + "days"
    started = time.monotonic()
    assert section_problems("They wait.", page + " They wait.") == []
    assert page_number_problems([claim("They wait.")], {(DOCUMENT, 1): page}) == []
    assert time.monotonic() - started < 10
