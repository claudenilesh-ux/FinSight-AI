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
#     review, 2026-12-22).
#
# The same function, find_numbers, reads both the data and the model's text.

import re
from decimal import Decimal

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
