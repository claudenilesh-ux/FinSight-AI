"""Lengths of time in a copied risk line (Gemini retest, 2026-12-25): "More than 60 days
past due 75,000" reached the memo as "More than days past due"."""

import uuid

import pytest

from agents.durations import NAMES, duration_problems, in_words, risks_in_words
from ai.words import numeric_number_words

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
        # No one-word name, a part of a number, and half of a range stay as they are.
        ("Paid in 45 days", "Paid in 45 days", "Paid in 45 days"),
        ("Paid in 2.5 years", "Paid in 2.5 years", "Paid in 2.5 years"),
        ("Paid in 1,060 days", "Paid in 1,060 days", "Paid in 1,060 days"),
        ("Paid in 30 to 60 days", "Paid in 30 to 60 days", "Paid in 30 to 60 days"),
        ("Paid in 30-60 days", "Paid in 30-60 days", "Paid in 30-60 days"),
        # "per thirty" would be refused as a number word.
        ("A fee per 30 days", "A fee per 30 days", "A fee per 30 days"),
        # The page gives this number, but for another line.
        ("More than 5 days past due", PAGE, "More than 5 days past due"),
        ("After twelve (12) months", "After twelve (12) months", "After twelve (12) months"),
        # Not a length of time.
        ("Owes 60 percent", "Owes 60 percent", "Owes 60 percent"),
    ],
)
def test_a_length_of_time_is_written_in_words(line, page, expected):
    assert in_words(line, page) == expected


# The words Python writes must pass the claim checks: no numeric context.
@pytest.mark.parametrize("name", NAMES.values())
def test_each_number_word_may_stand_before_a_unit(name):
    assert numeric_number_words(f"More than {name} days past due") == []


def test_the_risks_keep_their_citations_and_the_originals_stay():
    original = claim("More than 60 days past due 75,000")
    changed = risks_in_words([original], PAGES)
    assert changed == [claim("More than sixty days past due 75,000")]
    assert original["template"] == "More than 60 days past due 75,000"


@pytest.mark.parametrize(
    "template, words",
    [
        ("More than days past due", "leaves out the number of a length of time"),
        ("More than ninety days past due", "gives a length of time that its cited pages do not"),
    ],
)
def test_the_critic_refuses_a_lost_or_changed_number(template, words):
    problems = duration_problems([claim("Leased for five years."), claim(template)], PAGES)
    assert len(problems) == 1
    assert problems[0].startswith("claim 2 " + words)


@pytest.mark.parametrize("template", ["More than sixty days past due", "Past due", "Aging of receivables"])
def test_the_critic_accepts_the_right_number_or_none(template):
    assert duration_problems([claim(template)], PAGES) == []


# "within days" is what this page itself says.
def test_words_of_the_page_itself_are_fine():
    pages = {(DOCUMENT, 1): "Paid within days. Others paid within 60 days."}
    assert duration_problems([claim("Paid within days.")], pages) == []


# Contracts often write a number twice.
def test_a_number_given_twice_counts_once():
    pages = {(DOCUMENT, 1): "The lease ends after twelve (12) months."}
    assert duration_problems([claim("The lease ends after twelve months.")], pages) == []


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
    ],
)
def test_each_form_of_a_lost_number_is_refused(line, written):
    problems = duration_problems([claim(written)], {(DOCUMENT, 1): line})
    assert len(problems) == 1
    assert "leaves out the number" in problems[0]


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
        ("Paid within 60 days. More than 30 days past due", "Sixty days past due"),
    ],
)
def test_each_form_of_a_changed_number_is_refused(line, written):
    problems = duration_problems([claim(written)], {(DOCUMENT, 1): line})
    assert len(problems) == 1
    assert "gives a length of time" in problems[0]


@pytest.mark.parametrize(
    "line, written",
    [
        ("Overdue for 60 calendar days", "Overdue for calendar"),
        ("The line is tested once a year.", "The line is tested each year."),
        ("The company met this covenant at the year end.", "Year end covenant met"),
        ("Leased for five years.", "Leased for five years."),
        ("More than 60 days past due 75,000", "Receivables past due more than sixty days"),
    ],
)
def test_harmless_words_about_time_pass(line, written):
    assert duration_problems([claim(written)], {(DOCUMENT, 1): line}) == []


# An aging table: each line's own number passes, whichever line comes first.
def test_every_line_of_an_aging_table_may_be_quoted():
    page = "More than 30 days past due 5\nMore than 60 days past due 75,000\nMore than 90 days past due 10"
    pages = {(DOCUMENT, 1): page}
    assert in_words("More than 90 days past due 75,000", page) == "More than 90 days past due 75,000"
    for name in ["thirty", "sixty", "ninety"]:
        assert duration_problems([claim(f"More than {name} days past due")], pages) == []
