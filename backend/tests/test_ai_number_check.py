# Tests for the number check: every number in a model's text must come from the data.
# The cases are the "Number check" rows of the Evals table in spec 03, each with its
# full allowed list.

from decimal import Decimal

import pytest

from ai.explanations import allowed_numbers, build_data
from ai.number_check import (
    disallowed_numbers,
    find_numbers,
    find_plain_numbers,
    find_scaled_numbers,
    has_unclear_unit_header,
    has_unit_header,
    units_of,
)
from validations.results import Figure, Period, Ratio


@pytest.mark.parametrize(
    "text, allowed",
    [
        ("1.1 times", [Decimal("1.10")]),
        ("paid 60,000", [Decimal("-60000")]),
        ("-60,000", [Decimal("-60000")]),
        ("12.5%", [Decimal("12.50")]),
        ("ratio is 1.10.", [Decimal("1.10")]),
    ],
)
def test_allowed_numbers_pass(text, allowed):
    assert disallowed_numbers(text, allowed) == []


@pytest.mark.parametrize(
    "text, allowed, problems",
    [
        ("1.2 million", [Decimal("1.20")], ["1.2 million"]),
        ("880k", [Decimal("880000")], ["880k"]),
        ("880", [Decimal("880000")], ["880"]),
        ("1.9", [Decimal("1.89")], ["1.9"]),
        # Other scale words, with any spaces and any case. The number itself is allowed.
        ("1.2mn", [Decimal("1.2")], ["1.2mn"]),
        ("880  k", [Decimal("880")], ["880  k"]),
        ("3 Billion", [Decimal("3")], ["3 Billion"]),
    ],
)
def test_other_numbers_fail(text, allowed, problems):
    assert disallowed_numbers(text, allowed) == problems


# The overdue share data says "60 days" in its question, formula and figure name,
# so the model may say it too.
def test_number_from_the_question_is_allowed():
    ratio = Ratio(
        name="overdue_share",
        question="Are its customers paying late?",
        formula="Receivables more than 60 days late ÷ trade receivables",
        unit="percent",
        value=Decimal("7.50"),
        maximum=Decimal("10"),
    )
    period = Period(measurement="point_in_time", end="2025-12-31")
    figures = [
        Figure(name="receivables_over_60_days_late", status="found",
               amount=Decimal("60000"), currency="AED", period=period),
        Figure(name="trade_receivables", status="found",
               amount=Decimal("800000"), currency="AED", period=period),
    ]  # fmt: skip
    allowed = allowed_numbers(build_data("Dubai Star Trading LLC", ratio, figures))
    assert disallowed_numbers("more than 60 days", allowed) == []
    # And a number that is not in the data still fails.
    assert disallowed_numbers("more than 90 days", allowed) == ["90"]


@pytest.mark.parametrize(
    "text, numbers",
    [
        # Commas between groups of three digits are removed.
        ("880,000", ["880000"]),
        ("1,234,567.89", ["1234567.89"]),
        # "1,2" is two numbers.
        ("1,2", ["1", "2"]),
        # The last group must have exactly three digits.
        ("1,2345", ["1", "2345"]),
        ("12345,678", ["12345", "678"]),
        # The last dot ends the sentence.
        ("1.10.", ["1.10"]),
        # Signs and percent are not part of the number.
        ("-60,000 and −5 and 12.5%", ["60000", "5", "12.5"]),
        # Digits inside words count.
        ("Q1", ["1"]),
        # A hyphen between digits splits them.
        ("2024-2025", ["2024", "2025"]),
        ("no numbers here", []),
    ],
)
def test_find_numbers(text, numbers):
    expected = []
    for number in numbers:
        expected.append(Decimal(number))
    assert find_numbers(text) == expected


def test_equal_values_match_whatever_the_decimals():
    assert disallowed_numbers("1.1 and 1.10 and 1.100", [Decimal("1.1")]) == []


@pytest.mark.parametrize(
    "text", ["880k", "880 k", "880K", "1.2m", "1.2 m", "2bn", "5 thousand", "3 billion"]
)
def test_every_scale_word_fails(text):
    # Even when the number itself is allowed.
    allowed = [Decimal("880"), Decimal("1.2"), Decimal("2"), Decimal("5"), Decimal("3")]
    assert disallowed_numbers(text, allowed) == [text]


# "12 months" and "1.10 times" are not scale words: the word must end right after it.
def test_words_that_start_like_a_scale_word_pass():
    allowed = [Decimal("12"), Decimal("1.10")]
    assert disallowed_numbers("12 months, 1.10 times, 12 kinds", allowed) == []


# The scale words the cases above do not cover yet, one plural of each word, and a
# tab or a newline between the number and the word. Each number itself is allowed,
# so only the scale word makes it fail.
@pytest.mark.parametrize(
    "text, allowed, problems",
    [
        ("2 b", [Decimal("2")], ["2 b"]),
        ("2 mln", [Decimal("2")], ["2 mln"]),
        ("2 bln", [Decimal("2")], ["2 bln"]),
        ("2 trillion", [Decimal("2")], ["2 trillion"]),
        ("2 lakh", [Decimal("2")], ["2 lakh"]),
        ("2 crore", [Decimal("2")], ["2 crore"]),
        ("2 thousands", [Decimal("2")], ["2 thousands"]),
        ("2 millions", [Decimal("2")], ["2 millions"]),
        ("2 billions", [Decimal("2")], ["2 billions"]),
        ("2 trillions", [Decimal("2")], ["2 trillions"]),
        ("2 lakhs", [Decimal("2")], ["2 lakhs"]),
        ("2 crores", [Decimal("2")], ["2 crores"]),
        ("2\tmillion", [Decimal("2")], ["2\tmillion"]),
        ("2\nmillion", [Decimal("2")], ["2\nmillion"]),
    ],
)
def test_more_scale_words_fail(text, allowed, problems):
    assert disallowed_numbers(text, allowed) == problems


# Words that only start like a scale word are not scale words, so these pass.
@pytest.mark.parametrize(
    "text, allowed",
    [
        ("12 months", [Decimal("12")]),
        ("1.10 times", [Decimal("1.10")]),
        ("12 kinds", [Decimal("12")]),
    ],
)
def test_words_like_scale_words_pass(text, allowed):
    assert disallowed_numbers(text, allowed) == []


# ---------- Scale words the source writes (spec 06, second PR 8 review, 2026-12-22) ----------


def test_find_scaled_numbers_reads_value_and_scale_word():
    text = "AED 2 Million and 3.5  bn, but 12 months and 500,000."
    assert find_scaled_numbers(text) == [(Decimal("2"), "million"), (Decimal("3.5"), "bn")]


def test_a_scaled_number_in_the_allowed_pairs_passes():
    allowed_scaled = [(Decimal("2"), "million")]
    assert disallowed_numbers("AED 2 MILLION", [], allowed_scaled) == []


def test_a_scaled_number_with_another_scale_word_fails():
    allowed_scaled = [(Decimal("2"), "million")]
    assert disallowed_numbers("AED 2 bn", [Decimal("2")], allowed_scaled) == ["2 bn"]


def test_without_allowed_pairs_a_scale_word_still_always_fails():
    # Spec 03's explanations pass no pairs, so their rule is unchanged.
    assert disallowed_numbers("AED 2 million", [Decimal("2")]) == ["2 million"]


# ---------- Plain numbers and unit headers (third PR 8 review, 2026-12-22) ----------


def test_find_plain_numbers_leaves_out_numbers_with_a_scale_word():
    text = "Note 5: a line of AED 2 million and AED 500,000."
    assert find_plain_numbers(text) == [Decimal("5"), Decimal("500000")]


@pytest.mark.parametrize(
    "text",
    [
        "Statement (AED '000)",
        "AED 000",
        "AED'000",
        "AED (000)",
        "AED 000s",
        "AED \u2019000",
        "usd '000",
        "Amounts in thousands",
        "Thousands of AED",
    ],
)
def test_each_thousands_header_is_found(text):
    assert units_of(text) == ["thousand"]


@pytest.mark.parametrize("text", ["(USD millions)", "AED million", "Amounts in millions"])
def test_each_millions_header_is_found(text):
    assert units_of(text) == ["million"]


@pytest.mark.parametrize(
    "text", ["AED 500,000", "AED 1,000", "Revenue 4,200,000", "the company has 1000 staff"]
)
def test_an_amount_is_not_a_unit_header(text):
    assert units_of(text) == []


def test_has_unit_header():
    assert has_unit_header("Cash is 310 (AED '000).", "thousand")
    assert not has_unit_header("Cash is 310.", "thousand")
    assert not has_unit_header("Cash is 310 (AED '000).", "million")


# Final PR 8 review (2026-12-22): short unit headers, one test each, reuse the PDF
# reader's SHORT_SCALE pattern.
@pytest.mark.parametrize(
    "header",
    ["AED mn", "AED m", "AED k", "AED th", "AED mio", "AED mm", "AED mln", "AED bn", "USD bn",
     "USD b", "(AED mn)", "AED(k)", "aed MN"],
)
def test_each_short_unit_header_is_unclear(header):
    assert has_unclear_unit_header(f"Statement ({header})\nRevenue 4.8")


@pytest.mark.parametrize(
    "text",
    ["Statement (AED '000)", "AED 500,000", "AED million", "Revenue 4.8", "AED bank balances"],
)
def test_other_texts_have_no_unclear_unit_header(text):
    assert not has_unclear_unit_header(text)
