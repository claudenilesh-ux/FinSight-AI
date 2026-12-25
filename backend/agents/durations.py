# Lengths of time in a copied risk line, such as "More than 60 days past due" (Gemini
# retest, 2026-12-25).
#
# A memo claim may hold no digit, so the writer left the "60" out and the memo said "More
# than days past due". Now Python writes such a number in words before the writer sees the
# line ("More than sixty days past due"), and the critic checks it against the cited page:
# the number still comes from the document, never from the model.
#
# Only a whole number with a one-word name (1 to 20, 30, 40, ... 90) is written in words.
# "45 days" stays as it is, and the writer must then leave the whole phrase out.

import re

from agents.claims import cited_pages, to_claim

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

UNIT = r"(day|week|month|year)s?\b"
# "60 days", "60-day". Not the "5 years" of "2.5 years", and not the "60 days" of
# "30-60 days": half of a range would say something else.
IN_DIGITS = re.compile(r"(?<![\w.,\-\u2013/])(\d{1,2})([\s-]+)" + UNIT, re.IGNORECASE)
IN_WORDS = re.compile(r"\b(" + "|".join(NAMES.values()) + r")[\s-]+" + UNIT, re.IGNORECASE)
# The "(12)" of "twelve (12) months".
NUMBER_IN_BRACKETS = re.compile(r"\s*\(\d+\)\s*")
# The word before a unit: "than days".
WORD_AND_UNIT = re.compile(r"\b([a-z]+)\s+" + UNIT, re.IGNORECASE)
# The end of the text before a number that makes it the second half of a range: "30 to ".
RANGE_START = re.compile(r"\d\s*(to|and|or|-|\u2013)\s*$", re.IGNORECASE)


# The lengths of time a text gives, as (number in words, unit): ("sixty", "day").
# "twelve (12) months" counts as "twelve months".
def durations_in(text: str) -> list[tuple[str, str]]:
    text = NUMBER_IN_BRACKETS.sub(" ", text)
    found = []
    for match in IN_DIGITS.finditer(text):
        name = NAMES.get(int(match.group(1)))
        if name is not None:
            found.append((name, match.group(3).lower()))
    for match in IN_WORDS.finditer(text):
        found.append((match.group(1).lower(), match.group(2).lower()))
    return found


# The line with each length of time in words, but only when the page gives the same one:
# a model that copied "90 days" from a page that says "60 days" gets no help.
def in_words(line: str, page_text: str) -> str:
    on_page = durations_in(page_text)
    text = ""
    position = 0
    for match in IN_DIGITS.finditer(line):
        name = NAMES.get(int(match.group(1)))
        before = line[: match.start()]
        if name is None or RANGE_START.search(before) is not None:
            continue
        if (name, match.group(3).lower()) not in on_page:
            continue
        if before.strip() == "":
            name = name.capitalize()
        text = text + line[position : match.start()] + name
        position = match.end(1)
    return text + line[position:]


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


# True when the claim has "than days" where the page has "than 60 days".
def leaves_number_out(template: str, page_text: str) -> bool:
    for match in WORD_AND_UNIT.finditer(template):
        word = match.group(1)
        unit = match.group(2)
        with_number = rf"\b{word}\s+\d[\d.,]*[\s-]+{unit}s?\b"
        if re.search(with_number, page_text, re.IGNORECASE) is None:
            continue
        if re.search(rf"\b{word}\s+{unit}s?\b", page_text, re.IGNORECASE) is None:
            return True
    return False


# The critic's problems of the document claims: a number lost from the middle of a phrase,
# or a length of time that no cited page gives.
def duration_problems(claims: list, pages: dict) -> list[str]:
    problems = []
    for i, claim in enumerate(claims, start=1):
        template = to_claim(claim).template
        page_text = cited_text(claim, pages)
        if leaves_number_out(template, page_text):
            problems.append(
                f"claim {i} leaves out the number of a length of time: copy its number "
                "word from the risk, or leave the whole phrase out"
            )
        on_page = durations_in(page_text)
        for duration in durations_in(template):
            if duration not in on_page:
                problems.append(f"claim {i} gives a length of time that its cited pages do not")
                break
    return problems
