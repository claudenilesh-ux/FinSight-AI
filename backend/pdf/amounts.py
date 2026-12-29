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
SCALE = re.compile(r"(?<![\d,.])000s?\b|\bthousands?\b|\b[mb]illions?\b", re.IGNORECASE)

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


# Currencies written in words (spec 16, R6). "Dirhams" alone could be Moroccan.
CURRENCY_NAMES = {
    "AED": re.compile(r"\b(?:united arab emirates|u\.?a\.?e\.?)\s+dirhams?\b", re.IGNORECASE),
    "USD": re.compile(r"\b(?:united states|u\.?s\.?)\s+dollars?\b|\bUS\$", re.IGNORECASE),
}
# The same currency twice: "AED (AED)" or 'AED ("AED")'.
TWICE = re.compile(r"\b(AED|USD)\s*\(\s*[\"'“”‘’]*\1[\"'“”‘’]*\s*\)")

# The unit in words: "in thousands of AED" or "AED in thousands".
SCALE_WORDS = r"(thousands?|millions?|['’‘]?000s?)"
SCALE_THEN_CURRENCY = re.compile(rf"\bin\s+{SCALE_WORDS}\s+(?:of\s+)?(AED|USD)\b", re.IGNORECASE)
CURRENCY_THEN_SCALE = re.compile(rf"\b(AED|USD)\s*,?\s+in\s+{SCALE_WORDS}(?!\w)", re.IGNORECASE)
# Other currencies. A page read through words must not name one of them.
FOREIGN_CURRENCY = re.compile(
    r"\b(?:SAR|QAR|OMR|BHD|KWD|EUR|GBP|INR|EGP|JOD|PKR|CHF|JPY|CNY)\b|[€£¥₹]"
    r"|(?i:\b(?:riyals?|rials?|dinars?|euros?|pounds?|rupees?|francs?|yen|yuan|renminbi)\b)"
)


# Put the codes in place of the words: "UAE Dirhams (AED)" becomes "AED".
def with_currency_codes(text: str) -> str:
    for code, name in CURRENCY_NAMES.items():
        # The space keeps "US$500" readable as "USD 500".
        text = name.sub(code + " ", text)
    return TWICE.sub(r"\1", text)


# The different units that the currency codes of a text give, such as [("AED", 1000)].
def units_at_codes(text: str) -> list[tuple[str, int]]:
    answers = []
    for currency, scale in CURRENCY_AND_SCALE.findall(text):
        answer = (currency.upper(), scale_to_multiplier(scale))
        if answer not in answers:
            answers.append(answer)
    return answers


# The unit of a page that says "in thousands of AED". The phrase must be the only place
# that names a currency or a scale, or we cannot be sure.
# Returns None when it is not clear.
def unit_of_phrases(text: str) -> tuple[str, int] | None:
    answers = set()
    for scale, currency in SCALE_THEN_CURRENCY.findall(text):
        answers.add((currency.upper(), scale_to_multiplier(scale)))
    for currency, scale in CURRENCY_THEN_SCALE.findall(text):
        answers.add((currency.upper(), scale_to_multiplier(scale)))
    rest = CURRENCY_THEN_SCALE.sub(" ", SCALE_THEN_CURRENCY.sub(" ", text))
    if len(answers) != 1:
        return None
    if CURRENCY_AND_SCALE.search(rest) or SCALE.search(rest) or FOREIGN_CURRENCY.search(rest):
        return None
    return answers.pop()


# The multipliers that such phrases name, such as {1000}. The answer check uses them too.
def multipliers_of_phrases(text: str) -> set[int]:
    multipliers = set()
    for scale, _ in SCALE_THEN_CURRENCY.findall(text):
        multipliers.add(scale_to_multiplier(scale))
    for _, scale in CURRENCY_THEN_SCALE.findall(text):
        multipliers.add(scale_to_multiplier(scale))
    return multipliers


def has_unit_phrase(text: str) -> bool:
    return (
        SCALE_THEN_CURRENCY.search(text) is not None
        or CURRENCY_THEN_SCALE.search(text) is not None
    )


# Find the currency of a page and what its amounts must be multiplied by.
# Example: a page that says "AED '000" gives ("AED", 1000).
# Returns None if the page does not say it clearly.
def find_currency(page_text: str) -> tuple[str, int] | None:
    text = with_currency_codes(page_text)
    if SHORT_SCALE.search(text):
        return None
    if has_unit_phrase(text):
        return unit_of_phrases(text)

    answers = units_at_codes(text)
    written_as_codes = units_at_codes(page_text)
    if len(answers) == 2 and len(written_as_codes) == 1:
        # "AED '000" in the heading and "UAE Dirhams" in a sentence: the heading counts.
        currency, multiplier = written_as_codes[0]
        if multiplier > 1 and (currency, 1) in answers:
            answers = written_as_codes

    # No answer, or two different answers? Then we cannot be sure.
    if len(answers) != 1:
        return None
    # The unit comes only from words: no other currency may be named.
    if len(written_as_codes) == 0 and FOREIGN_CURRENCY.search(text):
        return None

    currency, multiplier = answers[0]
    # The page mentions thousands or millions, but not beside the currency.
    # That is not clear enough.
    if multiplier == 1 and SCALE.search(text):
        return None
    return currency, multiplier
