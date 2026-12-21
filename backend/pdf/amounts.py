# Turns the text of an amount into a number, and finds the currency of a page.
#
# The patterns below are "regular expressions". A pattern describes what a piece of
# text looks like, so Python can search for it. \d means "any digit".

import re
from decimal import Decimal

# A number such as 1,400,000 or 250.50.
AMOUNT = re.compile(r"(\d{1,3}(,\d{3})+|\d+)(\.\d+)?")

# Text that is probably meant as an amount, even if we cannot read it.
# A dash alone also counts, because accountants write it for "nothing".
LOOKS_LIKE_AMOUNT = re.compile(r"[(\-–—]*\d[\d.,]*\)?|[-–—]")

# A currency, and sometimes a scale after it: "AED", "AED '000", "AED (000)" or "USD millions".
CURRENCY_AND_SCALE = re.compile(
    r"\b(AED|USD)\b\s*(\(?['’‘]?000s?\b|thousands?|millions?)?", re.IGNORECASE
)

# A scale anywhere on the page, with or without a currency beside it.
# "000" counts only when it stands alone. In 1,000 it is part of a number.
SCALE = re.compile(r"(?<![\d,.])000s?\b|\bthousands?\b|\bmillions?\b", re.IGNORECASE)

# Short forms of a scale beside the currency, such as "AED k" or "USD mn".
# We do not guess what they mean, so the amounts on that page are unclear.
SHORT_SCALE = re.compile(
    r"\b(AED|USD)[ \t]*\(?(k|th|m|mm|mn|mln|mio|b|bn|billions?)\b", re.IGNORECASE
)


# "1,400,000" becomes 1400000. "(90,000)" becomes -90000.
# Returns None if the text is not a proper number. We never guess.
def parse_amount(text: str) -> Decimal | None:
    is_negative = False

    # Accountants write negative numbers in brackets.
    if text.startswith("(") and text.endswith(")"):
        is_negative = True
        text = text[1:-1]  # Remove the first and the last character.
    elif text.startswith("-"):
        is_negative = True
        text = text[1:]  # Remove the first character.

    if not AMOUNT.fullmatch(text):
        return None

    amount = Decimal(text.replace(",", ""))
    if is_negative:
        return -amount
    return amount


# "thousands" means each amount must be multiplied by 1,000.
def scale_to_multiplier(scale: str) -> int:
    if scale == "":
        return 1
    if scale.lower().startswith("m"):
        return 1_000_000
    return 1_000


# Find the currency of a page and what its amounts must be multiplied by.
# Example: a page that says "AED '000" gives ("AED", 1000).
# Returns None if the page does not say it clearly.
def find_currency(page_text: str) -> tuple[str, int] | None:
    # Collect the different answers on this page.
    answers = []
    for currency, scale in CURRENCY_AND_SCALE.findall(page_text):
        answer = (currency.upper(), scale_to_multiplier(scale))
        if answer not in answers:
            answers.append(answer)

    # No answer, or two different answers? Then we cannot be sure.
    if len(answers) != 1:
        return None

    if SHORT_SCALE.search(page_text):
        return None

    currency, multiplier = answers[0]
    # The page mentions thousands or millions, but not beside the currency,
    # for example "In thousands of AED". That is not clear enough.
    if multiplier == 1 and SCALE.search(page_text):
        return None
    return currency, multiplier
