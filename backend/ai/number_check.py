# Checks that every number in a model's text is a number Python gave the model.
#
# The rules (spec 03, R9):
#   - "880,000" is one number, 880000: commas between groups of three digits are removed.
#     "1,2" is two numbers, 1 and 2.
#   - A dot is a decimal point only between two digits, so in "1.10." the last dot
#     ends the sentence.
#   - Minus signs and "%" are ignored: numbers are compared without sign or percent.
#   - Digits inside words count: "Q1" gives 1.
#   - A hyphen between digits splits them: "2024-2025" gives 2024 and 2025.
#   - Equal means equal in value: 1.1 equals 1.10, but 1.9 does not equal 1.89.
#   - A number followed by a scale word ("880k", "1.2 million", "3 crore") fails, because
#     the data of an explanation never uses scale words. The answer checks of spec 06 may
#     allow one: a number with a scale word passes when the same number with the same
#     scale word is in a cited source (allowed_scaled; changed after the second PR 8
#     review, 2026-12-22). The answer checks also give find_plain_numbers and units_of:
#     a number a source writes with a scale word, or under a unit header such as
#     "AED '000", is not allowed bare (third PR 8 review, 2026-12-22); under a short
#     header such as "AED mn" no bare number is allowed (has_unclear_unit_header, final
#     PR 8 review, 2026-12-22).
#
# The same function, find_numbers, reads both the data and the model's text.

import re
from decimal import Decimal

from pdf.amounts import SHORT_SCALE, multipliers_of_phrases, with_currency_codes

# One number. Read it as:
#   \d{1,3}(?:,\d{3})+    1 to 3 digits, then groups of ",ddd" ...
#   (?!\d)                ... and the last group has exactly 3 digits
#   |\d+                  or just digits without commas
#   (?:\.\d+)?            then maybe a dot and more digits (the decimals)
NUMBER = re.compile(r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?")

# A scale word right after a number, with any spaces between them: "880k", "1.2 mn",
# "3  Billion", "2 lakhs". Upper or lower case. Read it as:
#   \s*          any spaces, or none
#   k|m|mn|...    one of the scale words; "s?" also allows the plural ("millions")
#   \b           the word ends here, so "12 months" does not count as "12 m"
SCALE_WORD = re.compile(
    r"\s*(?:k|m|mn|mln|b|bn|bln|thousands?|millions?|billions?|trillions?|lakhs?|crores?)\b",
    re.IGNORECASE,
)


# A unit header says that the bare amounts of a page are thousands or millions (third PR 8
# review, 2026-12-22): "AED '000", "AED 000", "AED (000)", "AED 000s", "in thousands",
# "thousands of AED"; "USD millions", "in millions", "millions of AED". Read it as:
#   (?:AED|USD)\s*\(?\s*['’‘]?   the currency, maybe a bracket and a quote ...
#   000s?\b                      ... then "000" or "000s" standing alone
# So "AED 500,000" is an amount, not a header: "500,000" does not start with 000.
THOUSANDS_HEADER = re.compile(
    r"\b(?:AED|USD)\s*\(?\s*['’‘]?\s*000s?\b"
    r"|\b(?:AED|USD)\s*\(?\s*thousands?\b"
    r"|\bin\s+(?:thousands\b|thousand\s+(?:AED|USD)\b|['’‘]?000s?\s+of\b)"
    r"|\b(?:AED|USD)\s*,?\s+in\s+['’‘]?000s?\b"
    r"|\bthousands\s+of\b",
    re.IGNORECASE,
)
MILLIONS_HEADER = re.compile(
    r"\b(?:AED|USD)\s*\(?\s*millions?\b|\bin\s+(?:millions\b|million\s+(?:AED|USD)\b)|\bmillions\s+of\b",
    re.IGNORECASE,
)

# The scale word of each unit header, as find_scaled_numbers writes it.
UNIT_HEADERS = {"thousand": THOUSANDS_HEADER, "million": MILLIONS_HEADER}
UNIT_MULTIPLIERS = {"thousand": 1_000, "million": 1_000_000}


# Turn the text of one number, such as "880,000.00", into a Decimal.
def to_decimal(number_text: str) -> Decimal:
    return Decimal(number_text.replace(",", ""))


# Every number in the text, in order.
def find_numbers(text: str) -> list[Decimal]:
    numbers = []
    for match in NUMBER.finditer(text):
        numbers.append(to_decimal(match.group()))
    return numbers


# True when a scale word such as "k" or "million" follows the number that ends at `end`.
def has_scale_word(text: str, end: int) -> bool:
    return SCALE_WORD.match(text, end) is not None


# The scale word after the number that ends at `end`, without spaces and in lower case,
# so "2  Million" and "2 million" give the same "million".
def scale_word_after(text: str, end: int) -> str:
    return SCALE_WORD.match(text, end).group().strip().lower()


# Every number of the text that has a scale word after it, as (value, scale word):
# "AED 2 million" gives (2, "million"). Signs are ignored, as everywhere here.
def find_scaled_numbers(text: str) -> list[tuple[Decimal, str]]:
    scaled = []
    for match in NUMBER.finditer(text):
        if has_scale_word(text, match.end()):
            value = abs(to_decimal(match.group()))
            scaled.append((value, scale_word_after(text, match.end())))
    return scaled


# Every number of the text WITHOUT a scale word after it, in order: "AED 2 million and
# 500,000" gives only 500000 (third PR 8 review, 2026-12-22).
def find_plain_numbers(text: str) -> list[Decimal]:
    numbers = []
    for match in NUMBER.finditer(text):
        if not has_scale_word(text, match.end()):
            numbers.append(to_decimal(match.group()))
    return numbers


# True when the text has a header of this unit ("thousand" or "million").
def has_unit_header(text: str, unit: str) -> bool:
    # "UAE Dirhams '000" counts like "AED '000" (spec 16, R7).
    text = with_currency_codes(text)
    if UNIT_HEADERS[unit].search(text) is not None:
        return True
    # Every phrase that the reader accepts, such as "AED in million".
    return UNIT_MULTIPLIERS[unit] in multipliers_of_phrases(text)


# True when the text has a short scale beside the currency, such as "AED mn", "AED k",
# "AED th", "AED mio" or "USD bn" (final PR 8 review, 2026-12-22). It reuses the PDF
# reader's SHORT_SCALE pattern, so the figures and the answer checks agree on what is
# unclear. We do not guess what such a header means, so the answer checks allow no bare
# number of that text.
def has_unclear_unit_header(text: str) -> bool:
    return SHORT_SCALE.search(with_currency_codes(text)) is not None


# The units whose header is in the text: [], ["thousand"], ["million"] or both.
def units_of(text: str) -> list[str]:
    units = []
    for unit in UNIT_HEADERS:
        if has_unit_header(text, unit):
            units.append(unit)
    return units


# The numbers in the text that are not allowed, as they are written in the text.
# An empty list means the text passed the check. A number with a scale word passes only
# when the same (value, scale word) pair is in allowed_scaled (from find_scaled_numbers).
def disallowed_numbers(
    text: str, allowed: list[Decimal], allowed_scaled: list[tuple[Decimal, str]] | None = None
) -> list[str]:
    if allowed_scaled is None:
        allowed_scaled = []
    # Signs are ignored on both sides, so compare values without their sign.
    allowed_values = set()
    for number in allowed:
        allowed_values.add(abs(number))

    problems = []
    for match in NUMBER.finditer(text):
        if has_scale_word(text, match.end()):
            pair = (abs(to_decimal(match.group())), scale_word_after(text, match.end()))
            if pair in allowed_scaled:
                continue
            # Include the scale word, so the log shows "880k" and not just "880".
            scale = SCALE_WORD.match(text, match.end()).group()
            problems.append(match.group() + scale)
            continue
        if to_decimal(match.group()) not in allowed_values:
            problems.append(match.group())
    return problems
