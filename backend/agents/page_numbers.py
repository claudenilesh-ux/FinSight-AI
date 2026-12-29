# Numbers in a copied document line: lengths of time and percentages (Gemini retests,
# 2026-12-25).
#
# A memo claim may hold no digit, so the writer left numbers out, and memos said "More
# than days past due" and "The five largest customers owe % of the amounts due". Now
# Python writes such a number in words before the writer sees the line ("sixty days",
# "forty-six percent"), and the claim checks compare it with the cited page: the number
# still comes from the document, never from the model.
#
# Not written in words: a range ("30 to 60 days"), a negative number, an amount of money,
# a multiple ("1.25 times"), and a percentage in a line that names a ratio or a figure of
# the engine (hard rule 2: their values come from the engine only). The writer must then leave the
# whole phrase out. The words around a number are compared too, so "ninety days" from
# another line of the page does not pass for this one.
#
# An amount after "of" is taken out by Python, together with the "of": the writer turned
# "Bank guarantees of AED 75,000 were issued" into "Bank guarantees of were issued"
# (Gemini rerun, 2026-12-26). The writer now gets "Bank guarantees were issued".
#
# This file works on plain text only; claims.py uses it for claims.

import re
from dataclasses import dataclass

from ai.words import CONTEXT_ONLY_NUMBER_WORDS, NUMBER_WORDS
from pdf.figures import FIGURES
from pdf.wordings import OTHER_WORDINGS
from rag.answer_checks import ratio_aliases_in
from rag.routing import normalise

# The names that are not put together from others.
NAMES = {
    0: "zero",
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
    11: "eleven",
    12: "twelve",
    13: "thirteen",
    14: "fourteen",
    15: "fifteen",
    16: "sixteen",
    17: "seventeen",
    18: "eighteen",
    19: "nineteen",
    20: "twenty",
    30: "thirty",
    40: "forty",
    50: "fifty",
    60: "sixty",
    70: "seventy",
    80: "eighty",
    90: "ninety",
}

TIME_UNITS = ["day", "week", "month", "year"]
PERCENT = "percent"
# The units whose numbers Python writes in words.
UNITS = TIME_UNITS + [PERCENT]
# The number of a multiple is never written, but its loss is seen: "at least times".
LOST_UNITS = UNITS + ["times"]
# An amount of money is never written either: "a line of AED from the bank".
CURRENCIES = ["aed", "usd", "eur", "gbp", "sar", "dirhams", "dollars", "euros"]
# The words that join two numbers to one: "30 to 60 days", "two hundred and ten", "seven
# point five".
JOINING_WORDS = ["to", "and", "or", "+", "point"]
# Words, numbers in digits (with "." and "," inside), "+" ("90+ days") and "%".
TOKEN = re.compile(r"per\s+cent\b|[a-z]+|\d+(?:[.,]\d+)*|\+|%")
# A percentage in digits: at most 100, with at most two decimals.
PERCENTAGE = re.compile(r"(\d{1,3})(?:\.(\d{1,2}))?")
# The signs before a negative number: "-5%".
MINUS_SIGNS = ["-", "\u2212", "\u2013"]
# Between two numbers, these show that they are not one range.
RANGE_ENDS = ["\n", ".", ";", ":"]
# The number given twice in "twelve (12) months".
NUMBER_IN_BRACKETS = re.compile(r"([a-z]+)(\s*\((\d{1,3})\))")
# The one given with its unit in "ten percent (10%)" or "sixty days (60 days)".
UNIT_IN_BRACKETS = re.compile(
    r"\s*\(\s*(\d{1,3}(?:\.\d{1,2})?)\s*(%|per\s+cent|percent|days?|weeks?|months?|years?)\s*\)"
)
# How far back the same number may start before such a bracket.
MOST_CHARACTERS_BEFORE_BRACKET = 100
# A year or a "000" heading after a currency is no amount: "All amounts in AED 2025".
NO_AMOUNT = re.compile(r"(19|20)\d\d|0+")
# More words that name a value the engine works out, or one close to it.
ENGINE_WORDS = [
    "margin",
    "margins",
    "ratio",
    "ratios",
    "profit",
    "profits",
    "revenue",
    "revenues",
    "sales",
    "turnover",
    "income",
    "earnings",
    "loan",
    "loans",
    "debt",
    "debts",
    "borrowings",
    "equity",
    "assets",
    "liabilities",
    "receivables",
    "coverage",
    "cover",
    # Other wordings that the reader knows (spec 16, R14).
    "overdraft",
    "overdrafts",
    "debtors",
    "receivable",
    "capex",
]
# An amount of money with the word that joins it to the line: " of AED 75,000", " worth
# USD 2.5 million". It goes only when one of WORDS_AFTER, a full stop or the end follows,
# so "of AED 10 or more", "of AED 10 each" and "of AED 10 a month" stay whole; and never
# as part of a range ("of AED 10 to AED 20").
CURRENCY_PATTERN = r"(?:" + "|".join(CURRENCIES) + r")\b"
WORDS_AFTER = [
    "was", "were", "is", "are", "has", "have", "had", "will", "from", "to", "on", "in", "by",
    "with", "for", "and", "that", "which", "due", "past", "overdue", "issued", "given",
    "granted", "secured", "pledged",
]  # fmt: skip
AMOUNT_PATTERN = (
    r"(?>\d+(?:,\d+)*(?:\.\d+)?)(?!\d)"
    r"(?>(?:\s?(?:thousand|million|billion|mn|bn|m|k)\b)?)(?![\w%])"
)
JOINED_AMOUNT = re.compile(
    r"(?P<before>\b[a-z]+)\s+(?P<joint>of|for|worth|totalling)\s+"
    rf"(?>{CURRENCY_PATTERN}\s?{AMOUNT_PATTERN}|{AMOUNT_PATTERN}\s?{CURRENCY_PATTERN})"
    rf"(?!\s*(?:to|and|,)\s*(?:{CURRENCY_PATTERN}\s?)?\d+(?!\d*\s*(?:day|week|month|year)))"
    r"(?!\s+and\s+(?:above|over|more|up|upwards|below|under|less)\b)"
    r"(?=\s*(?:[.,;:)]|$)|\s+(?:" + "|".join(WORDS_AFTER) + r")\b)",
    re.IGNORECASE,
)
# "In excess of AED 75,000", "is worth AED 75,000" and "in the amount of AED 75,000" mean
# nothing without the amount.
NEEDS_ITS_AMOUNT = [
    "excess", "out", "up", "short", "ahead", "instead", "consists", "consisting", "composed",
    "amount", "amounts", "value", "values", "sum", "sums", "total", "totals", "tune", "extent",
    "minimum", "maximum", "average", "price", "cost", "because", "that", "one", "all",
    "is", "are", "was", "were", "be", "been", "being", "now", "still", "not", "only", "each",
]  # fmt: skip
# Many verbs take "for" ("sued for", "asked for"), so it goes only after these.
NOUNS_WITH_FOR = [
    "guarantee", "guarantees", "loan", "loans", "facility", "facilities", "claim", "claims",
    "invoice", "invoices", "provision", "provisions", "allowance", "mortgage", "pledge",
]  # fmt: skip
# The words that are left alone when an amount is cut out: "guarantees of were issued".
WORDS_BEFORE_AMOUNTS = [
    "of", "for", "to", "at", "by", "from", "with", "worth", "totalling",
    "than", "least", "most", "above", "below", "over", "under", "exceeding",
]  # fmt: skip
# The most tokens one number may have before its unit ("one hundred and twenty point five").
MOST_NUMBER_TOKENS = 8


@dataclass
class Token:
    """One word or number of a text, in lower case, and where it stands."""

    text: str
    start: int
    end: int


# True for a number in digits or a number word ("sixty", "hundred", "one", "half").
def is_number(text: str) -> bool:
    if text[0].isdigit():
        return True
    return text in NUMBER_WORDS or text in CONTEXT_ONLY_NUMBER_WORDS


# "days" becomes "day", "%" and "per cent" become "percent"; any other word stays.
def one_unit(text: str) -> str:
    if text == "%" or text.split() == ["per", "cent"]:
        return PERCENT
    if text.endswith("s") and text[:-1] in TIME_UNITS:
        return text[:-1]
    return text


# A whole number from 0 to 999 in words: 46 is "forty-six", 180 "one hundred and eighty".
def number_name(number: int) -> str:
    if number in NAMES:
        return NAMES[number]
    if number < 100:
        return NAMES[number - number % 10] + "-" + NAMES[number % 10]
    name = NAMES[number // 100] + " hundred"
    if number % 100 > 0:
        name = name + " and " + number_name(number % 100)
    return name


# "7.5" is "seven point five", "46" is "forty-six"; None above 100 or for another form.
def percentage_name(text: str) -> str | None:
    match = PERCENTAGE.fullmatch(text)
    if match is None or float(text) > 100:
        return None
    name = number_name(int(match.group(1)))
    if match.group(2) is not None:
        name = name + " point"
        for digit in match.group(2):
            name = name + " " + NAMES[int(digit)]
    return name


# The text with the "(12)" of "twelve (12)" as spaces, so every position stays the same.
def without_double_numbers(text: str) -> str:
    for match in NUMBER_IN_BRACKETS.finditer(text):
        last_word = number_name(int(match.group(3))).replace("-", " ").split(" ")[-1]
        if last_word == match.group(1):
            spaces = " " * len(match.group(2))
            text = text[: match.start(2)] + spaces + text[match.end(2) :]
    for match in UNIT_IN_BRACKETS.finditer(text):
        name = percentage_name(match.group(1))
        if name is None:
            continue
        repeated = name.replace("-", " ").split(" ") + [one_unit(match.group(2))]
        before = text[max(0, match.start() - MOST_CHARACTERS_BEFORE_BRACKET) : match.start()]
        words = []
        for word in TOKEN.findall(before):
            words.append(one_unit(word))
        if words[-len(repeated) :] == repeated:
            text = text[: match.start()] + " " * len(match.group()) + text[match.end() :]
    return text


def tokens_of(text: str) -> list[Token]:
    # Only A to Z changes, so the positions are those of the original text.
    text = without_double_numbers(re.sub("[A-Z]", lower_letter, text))
    tokens = []
    for match in TOKEN.finditer(text):
        tokens.append(Token(one_unit(match.group()), match.start(), match.end()))
    return tokens


def lower_letter(match) -> str:
    return match.group().lower()


# The unit of the number that starts at `position`, or None.
def unit_after(tokens: list[Token], position: int) -> str | None:
    for token in tokens[position : position + MOST_NUMBER_TOKENS + 1]:
        if token.text in UNITS:
            return token.text
        if not is_number(token.text):
            return None
    return None


# True when two numbers make one range: "30-60 days", "30 to 60 days", "5%-10%", and also
# a table row "5% 10%". Not "30 days and 5%" (two units), and not two sentences or lines.
#   first, second  the positions of the last word of one number and the first of the next
def is_range(text: str, tokens: list[Token], first: int, second: int) -> bool:
    gap = text[tokens[first].end : tokens[second].start]
    for sign in RANGE_ENDS:
        if sign in gap:
            return False
    between = tokens[first + 1 : second]
    if len(between) > 0 and between[0].text in UNITS:
        if between[0].text != unit_after(tokens, second):
            return False
        between = between[1:]
    if len(between) == 0:
        return True
    return len(between) == 1 and between[0].text in JOINING_WORDS


# True when the number at `position` is the second part of a range: the 60 of "30-60 days".
def is_second_part(text: str, tokens: list[Token], position: int) -> bool:
    for before in range(position - 1, max(position - 4, -1), -1):
        if is_number(tokens[before].text):
            return is_range(text, tokens, before, position)
    return False


# True when the unit at `position` ends the first part of a range: the 5% of "5%-10%".
def is_first_part(text: str, tokens: list[Token], position: int) -> bool:
    if position < 1 or not is_number(tokens[position - 1].text):
        return False
    for after in range(position + 1, min(position + 3, len(tokens))):
        if is_number(tokens[after].text):
            if unit_after(tokens, after) is None:
                return False
            return is_range(text, tokens, position - 1, after)
    return False


# True when the percentage at `position` has a minus sign before it, also with spaces
# between, or stands alone in brackets: "-5%", "- 5%", "(5%)". A dash that starts a line
# is the mark of a list. A length of time is never negative.
def is_negative(text: str, tokens: list[Token], position: int) -> bool:
    unit = tokens[position + 1]
    if unit.text != PERCENT:
        return False
    line_start = text.rfind("\n", 0, tokens[position].start) + 1
    before = text[line_start : tokens[position].start].rstrip()
    if before.endswith("("):
        return text[unit.end :].lstrip().startswith(")")
    if before == "" or before[-1] not in MINUS_SIGNS:
        return False
    return before[:-1].strip() != ""


# The name of the number at `position` when it is a whole length of time or a percentage
# in digits ("60 days" gives "sixty"), else None.
def name_of_number(text: str, tokens: list[Token], position: int) -> str | None:
    number = tokens[position].text
    if not number[0].isdigit() or position + 1 >= len(tokens):
        return None
    if is_second_part(text, tokens, position) or is_first_part(text, tokens, position + 1):
        return None
    if is_negative(text, tokens, position):
        return None
    unit = tokens[position + 1].text
    if unit == PERCENT:
        return percentage_name(number)
    if unit in TIME_UNITS and number.isdigit() and len(number) <= 3:
        return number_name(int(number))
    return None


# The tokens of a text with each such number in words: "60 days" and "sixty days" give
# the same words. The words of one number all have that number's place in the text.
def tokens_in_words(text: str) -> list[Token]:
    tokens = tokens_of(text)
    in_words = []
    for position, token in enumerate(tokens):
        name = name_of_number(text, tokens, position)
        if name is None:
            in_words.append(token)
            continue
        for word in name.replace("-", " ").split(" "):
            in_words.append(Token(word, token.start, token.end))
    return in_words


def words_of(text: str) -> list[str]:
    words = []
    for token in tokens_in_words(text):
        words.append(token.text)
    return words


# The positions where the phrase stands in the words, one word after another.
def places_of(phrase: list[str], words: list[str]) -> list[int]:
    places = []
    for start in range(len(words) - len(phrase) + 1):
        if words[start : start + len(phrase)] == phrase:
            places.append(start)
    return places


# True when the line names a ratio or a figure of the engine: "Net profit margin is 25%",
# "Revenue grew by five percent" (refused since spec 10a).
def names_an_engine_value(line: str) -> bool:
    if len(ratio_aliases_in(normalise(line))) > 0:
        return True
    words = words_of(line)
    for word in ENGINE_WORDS:
        if word in words:
            return True
    for name, labels in FIGURES.items():
        # The other wordings that the reader knows name the same figures (spec 16, R14).
        for label in [name.replace("_", " ")] + labels + OTHER_WORDINGS.get(name, []):
            if len(places_of(words_of(label), words)) > 0:
                return True
    return False


# The text without its joined amounts: "guarantees of AED 75,000 were issued" becomes
# "guarantees were issued". An amount that cannot go without harm stays.
def without_amounts(text: str) -> str:
    kept = ""
    done = 0
    for match in JOINED_AMOUNT.finditer(text):
        before = match.group("before").lower()
        if before in NEEDS_ITS_AMOUNT:
            continue
        if match.group("joint").lower() == "for" and before not in NOUNS_WITH_FOR:
            continue
        kept = kept + text[done : match.end("before")]
        done = match.end()
    return kept + text[done:]


# The line with its lengths of time and percentages in words and without its joined
# amounts, but only when the whole line is on the page: a model that changed "60 days" to
# "90 days" gets no help.
def in_words(line: str, page_text: str) -> str:
    if len(places_of(words_of(line), words_of(page_text))) == 0:
        return line
    line = without_amounts(line)
    no_percentages = names_an_engine_value(line)
    tokens = tokens_of(line)
    text = ""
    done = 0  # how much of the line is in `text` already
    for position, token in enumerate(tokens):
        name = name_of_number(line, tokens, position)
        if name is None:
            continue
        unit = tokens[position + 1]
        if unit.text == PERCENT and no_percentages:
            continue
        if position == 0:
            name = name.capitalize()
        text = text + line[done : token.start] + name
        done = token.end
        if line[unit.start : unit.end] == "%":
            text = text + " " + PERCENT
            done = unit.end
    return text + line[done:]


# True for an amount in digits right before a number in words: "75,000" and "sixty" of two
# table rows are not one number.
def is_other_number(before: str, word: str) -> bool:
    return before[0].isdigit() and word in NUMBER_WORDS + CONTEXT_ONLY_NUMBER_WORDS


# Where the number that belongs to the unit at `position` starts, or None when the unit
# has none: "for two hundred days" gives the position of "two". One other word may stand
# between them ("ninety calendar days").
def number_start(words: list[str], position: int) -> int | None:
    last = position - 1
    if last >= 1 and not is_number(words[last]) and words[last] != "+":
        last = last - 1
    if last < 0 or not (is_number(words[last]) or words[last] == "+"):
        return None
    start = last
    while start > 0 and last - start < MOST_NUMBER_TOKENS:
        before = words[start - 1]
        joins = before in JOINING_WORDS and start > 1 and is_number(words[start - 2])
        if not is_number(before) and not joins:
            break
        if is_other_number(before, words[start]):
            break
        start = start - 1
    return start


# True when the page has this number with the same word before it and after its unit.
def page_gives_number(words: list[str], start: int, unit: int, page: list[str]) -> bool:
    first = max(start - 1, 0)
    phrase = words[first : unit + 2]
    for place in places_of(phrase, page):
        # At the start of a claim, "five days" may not be the end of "sixty-five days".
        if start > 0 or number_start(page, place + unit) == place:
            return True
    return False


# True when the line has "than days" and the page has it only with a number between.
def number_is_lost(words: list[str], unit: int, page: list[str]) -> bool:
    lost = False
    for place, word in enumerate(page):
        if word != words[unit]:
            continue
        start = number_start(page, place)
        if start is None:
            start = place
        if unit > 0 and (start == 0 or page[start - 1] != words[unit - 1]):
            continue
        if start == place:
            return False
        lost = True
    return lost


# True when the token after a currency is its amount: a number on the same line that is
# no year and no "000" heading.
def is_amount(page_text: str, page: list[Token], position: int) -> bool:
    if position >= len(page) or not is_number(page[position].text):
        return False
    if NO_AMOUNT.fullmatch(page[position].text) is not None:
        return False
    return "\n" not in page_text[page[position - 1].end : page[position].start]


# True when the line has "of AED from" and the page has "of AED" only before an amount.
def amount_is_lost(words: list[str], currency: int, page_text: str) -> bool:
    if currency + 1 < len(words) and is_number(words[currency + 1]):
        return False
    page = tokens_in_words(page_text)
    page_words = []
    for token in page:
        page_words.append(token.text)
    first = max(currency - 1, 0)
    lost = False
    for place in places_of(words[first : currency + 1], page_words):
        if not is_amount(page_text, page, place + currency - first + 1):
            return False
        lost = True
    return lost


# True when an amount of money starts at `position` of the page: "AED 75,000", or without
# a currency "75,000". A small number alone ("60 calendar days") is not an amount.
def amount_starts_at(page_text: str, page: list[Token], position: int) -> bool:
    if position < len(page) and page[position].text in CURRENCIES:
        return is_amount(page_text, page, position + 1)
    return is_amount(page_text, page, position) and "," in page[position].text


# True when the line has "guarantees of were" and the page has "guarantees of" only before
# an amount. "Of the" is fine when the page has these two words anywhere: then the writer
# shortened the line and did not cut a number out.
def phrase_is_cut(words: list[str], position: int, page_text: str) -> bool:
    if position == 0:
        return False
    after = words[position + 1 : position + 2]
    if len(after) == 1 and (is_number(after[0]) or after[0] in CURRENCIES):
        return False
    page = tokens_in_words(page_text)
    page_words = []
    for token in page:
        page_words.append(token.text)
    if len(after) == 1 and len(places_of([words[position], after[0]], page_words)) > 0:
        return False
    places = places_of(words[position - 1 : position + 1], page_words)
    for place in places:
        if not amount_starts_at(page_text, page, place + 2):
            return False
    return len(places) > 0


NUMBER_LOST = (
    "leaves out a number of its cited page: copy the number word from the risk, or leave "
    "the whole phrase out"
)
NUMBER_NOT_ON_PAGE = (
    "gives a number that its cited pages do not: copy the risk's words, or leave the whole "
    "phrase out"
)


# What is wrong with the numbers of a copied line, or None: a number lost from the middle
# of a phrase, or a length of time or percentage that the page does not give there.
def number_problem(line: str, page_text: str) -> str | None:
    words = words_of(line)
    page = words_of(page_text)
    page_without_amounts = words_of(without_amounts(page_text))
    tokens = tokens_in_words(line)
    for position, word in enumerate(words):
        # Python fills in the amount of "of {figure:trade_receivables}".
        has_placeholder = line[tokens[position].end :].lstrip().startswith("{")
        if word in WORDS_BEFORE_AMOUNTS and not has_placeholder:
            if phrase_is_cut(words, position, page_text):
                return NUMBER_LOST
        if word in CURRENCIES and amount_is_lost(words, position, page_text):
            return NUMBER_LOST
        if word not in LOST_UNITS:
            continue
        start = number_start(words, position)
        if start is None and number_is_lost(words, position, page):
            return NUMBER_LOST
        if start is None or word not in UNITS:
            continue
        if page_gives_number(words, start, position, page):
            continue
        if not page_gives_number(words, start, position, page_without_amounts):
            return NUMBER_NOT_ON_PAGE
    return None


# True when the words are one plain number right before a unit: "forty-six" or "seven
# point five" before "percent", "one hundred and eighty" before "days". Not "four point
# seven five last year" or "two million a year".
def is_plain_number(words: list[str], unit: str) -> bool:
    if unit == PERCENT and "point" in words:
        point = words.index("point")
        decimals = words[point + 1 :]
        if len(decimals) < 1 or len(decimals) > 2:
            return False
        for word in decimals:
            if word not in DIGIT_NAMES:
                return False
        return " ".join(words[:point]) in NAMES_TO_100
    if unit == PERCENT:
        return " ".join(words) in NAMES_TO_100
    return " ".join(words) in NAMES_TO_999


# Every name Python can write, with spaces between its words.
def names_up_to(last: int) -> list[str]:
    names = []
    for number in range(last + 1):
        names.append(number_name(number).replace("-", " "))
    return names


DIGIT_NAMES = names_up_to(9)
NAMES_TO_100 = names_up_to(100)
NAMES_TO_999 = names_up_to(999)


# The tokens of the page without the numbers that stay in digits and have no unit, and
# without the currency before them. The writer must leave exactly those out: "The 5 largest
# customers owe 46% of it" becomes "The largest customers owe forty-six percent of it".
def without_other_digits(tokens: list[Token]) -> list[Token]:
    kept = []
    for position, token in enumerate(tokens):
        if token.text[0].isdigit() and unit_after(tokens, position) is None:
            if len(kept) > 0 and kept[-1].text in CURRENCIES:
                kept.pop()
            continue
        kept.append(token)
    return kept


# True when the whole line is in these tokens of the page, word for word, and does not
# start or end inside a longer number ("five percent" of "five percent to ten percent").
def is_whole_in(words: list[str], page_text: str, page: list[Token]) -> bool:
    page_words = []
    for token in page:
        page_words.append(token.text)
    for place in places_of(words, page_words):
        last = place + len(words) - 1
        if page_words[last] in UNITS and is_first_part(page_text, page, last):
            continue
        if place > 0 and is_number(page_words[place]) and is_number(page_words[place - 1]):
            if not is_other_number(page_words[place - 1], page_words[place]):
                continue
        return True
    return False


# The page as it is, or without the amounts that Python or the writer leaves out.
def is_whole_on_page(words: list[str], page_text: str) -> bool:
    for text in [page_text, without_amounts(page_text)]:
        page = tokens_in_words(text)
        if is_whole_in(words, text, page):
            return True
        if is_whole_in(words, text, without_other_digits(page)):
            return True
    return False


# The line without the lengths of time and percentages that Python can check, so the
# number word check (claims.py) looks only at the others. The whole line must be on the
# page, so a number cannot move from one customer to another, and the number must be a
# plain one. A percentage in a line that names a ratio or a figure of the engine always
# stays.
def without_page_numbers(line: str, page_text: str) -> str:
    words = words_of(line)
    if not is_whole_on_page(words, page_text):
        return line
    tokens = tokens_in_words(line)
    no_percentages = names_an_engine_value(line)
    text = ""
    done = 0
    for position, word in enumerate(words):
        if word not in UNITS or (word == PERCENT and no_percentages):
            continue
        start = number_start(words, position)
        if start is None or not is_plain_number(words[start:position], word):
            continue
        if start > 0 and words[start - 1] in CURRENCIES:
            continue
        text = text + line[done : tokens[start].start] + " "
        done = tokens[position].end
    return text + line[done:]
