# Lengths of time in a copied risk line, such as "More than 60 days past due" (Gemini
# retest, 2026-12-25).
#
# A memo claim may hold no digit, so the writer left the "60" out and the memo said "More
# than days past due". Now Python writes such a number in words before the writer sees the
# line ("More than sixty days past due"), and the critic checks it against the cited page:
# the number still comes from the document, never from the model.
#
# Only a whole number with a one-word name (1 to 20, 30, 40, ... 90) is written in words.
# "45 days" and "30 to 60 days" stay as they are, and the writer must then leave the whole
# phrase out. The critic compares the words around the number too, so "ninety days" from
# another line of the page does not pass for this one.

import re
from dataclasses import dataclass

from agents.claims import cited_pages, to_claim
from ai.words import CONTEXT_ONLY_NUMBER_WORDS, NUMBER_WORDS, numeric_number_words

NAMES = {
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

UNITS = ["day", "week", "month", "year"]
# The words that join two numbers to one amount: "30 to 60 days", "two hundred and ten".
JOINING_WORDS = ["to", "and", "or", "+"]
# Words, numbers in digits (with "." and "," inside) and "+" ("90+ days").
TOKEN = re.compile(r"[a-z]+|\d+(?:[.,]\d+)*|\+")
# The number given twice in "twelve (12) months".
NUMBER_IN_BRACKETS = re.compile(r"([a-z]+)(\s*\((\d+)\))")
# The most tokens one number may have before its unit ("two hundred and ten").
MOST_NUMBER_TOKENS = 6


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


# "days" becomes "day"; any other word stays as it is.
def one_unit(text: str) -> str:
    if text.endswith("s") and text[:-1] in UNITS:
        return text[:-1]
    return text


# The text with the "(12)" of "twelve (12)" as spaces, so every position stays the same.
def without_double_numbers(text: str) -> str:
    for match in NUMBER_IN_BRACKETS.finditer(text):
        if NAMES.get(int(match.group(3)[:4])) == match.group(1):
            spaces = " " * len(match.group(2))
            text = text[: match.start(2)] + spaces + text[match.end(2) :]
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


# True when the number at `position` is the second part of a longer one: the 60 of
# "30-60 days" or of "30 to 60 days".
def is_second_part(tokens: list[Token], position: int) -> bool:
    if position >= 1 and is_number(tokens[position - 1].text):
        return True
    if position < 2 or tokens[position - 1].text not in JOINING_WORDS:
        return False
    return is_number(tokens[position - 2].text)


# The name of the number at `position` when it is a whole length of time in digits
# ("60 days" gives "sixty"), else None.
def name_of_length(tokens: list[Token], position: int) -> str | None:
    text = tokens[position].text
    if not text.isdigit() or len(text) > 2:
        return None
    if position + 1 >= len(tokens) or tokens[position + 1].text not in UNITS:
        return None
    if is_second_part(tokens, position):
        return None
    return NAMES.get(int(text))


# The words of a text, each length of time in words: "60 days" and "sixty days" are equal.
def words_of(text: str) -> list[str]:
    tokens = tokens_of(text)
    words = []
    for position, token in enumerate(tokens):
        name = name_of_length(tokens, position)
        if name is None:
            name = token.text
        words.append(name)
    return words


# The positions where the phrase stands in the words, one word after another.
def places_of(phrase: list[str], words: list[str]) -> list[int]:
    places = []
    for start in range(len(words) - len(phrase) + 1):
        if words[start : start + len(phrase)] == phrase:
            places.append(start)
    return places


# "per thirty days" would be refused as a number word (ai/words.py), so it stays "per 30".
def may_be_written(tokens: list[Token], position: int, name: str) -> bool:
    phrase = name + " days"
    if position > 0:
        phrase = tokens[position - 1].text + " " + phrase
    return len(numeric_number_words(phrase)) == 0


# The line with each length of time in words, but only when the whole line is on the page:
# a model that changed "60 days" to "90 days" gets no help.
def in_words(line: str, page_text: str) -> str:
    if len(places_of(words_of(line), words_of(page_text))) == 0:
        return line
    tokens = tokens_of(line)
    text = ""
    position_in_line = 0
    for position, token in enumerate(tokens):
        name = name_of_length(tokens, position)
        if name is None or not may_be_written(tokens, position, name):
            continue
        if position == 0:
            name = name.capitalize()
        text = text + line[position_in_line : token.start] + name
        position_in_line = token.end
    return text + line[position_in_line:]


# The text of the pages a claim cites, joined.
#   pages  {(document_id, page): text}
def cited_text(claim, pages: dict) -> str:
    texts = []
    for page in cited_pages(to_claim(claim)):
        if page in pages:
            texts.append(pages[page])
    return "\n".join(texts)


# The accepted risks (as JSON) with their lengths of time in words. Returns new claims.
def risks_in_words(claims: list[dict], pages: dict) -> list[dict]:
    changed = []
    for claim in claims:
        template = in_words(claim["template"], cited_text(claim, pages))
        changed.append({"template": template, "citations": claim["citations"]})
    return changed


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


# True when the claim has "than days" and the page has it only with a number between.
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


# The critic's problems of the document claims: a number lost from the middle of a phrase,
# or a length of time that no cited page gives. At most one problem per claim.
def duration_problems(claims: list, pages: dict) -> list[str]:
    problems = []
    for i, claim in enumerate(claims, start=1):
        words = words_of(to_claim(claim).template)
        page = words_of(cited_text(claim, pages))
        for position, word in enumerate(words):
            if word not in UNITS:
                continue
            start = number_start(words, position)
            if start is None and number_is_lost(words, position, page):
                problems.append(
                    f"claim {i} leaves out the number of a length of time: copy its number "
                    "word from the risk, or leave the whole phrase out"
                )
                break
            if start is not None and not page_gives_number(words, start, position, page):
                problems.append(
                    f"claim {i} gives a length of time that its cited pages do not: copy "
                    "the risk's words, or leave the whole phrase out"
                )
                break
    return problems
