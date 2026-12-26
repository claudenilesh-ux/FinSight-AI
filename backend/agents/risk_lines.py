# Finds document lines that may be credit risks, with fixed words and no model.
#
# Why: a review may say "no credit risks" only when that is true. A model once opened two
# pages that name a guarantee and a covenant and still handed in an empty list (Gemini
# rerun, 2026-12-25). So an empty list is accepted only when Python finds none of these
# words on the case's pages (submit_risks in agents/tools.py).
#
# The words can only stop a "no risks" answer and show the analyst where to look (its
# prompt lists the lines). They never add a risk to a memo: the risk analyst decides what
# to quote.

import re
import unicodedata

# Each entry is one kind of risk word, matched in small letters. "\b" is a word border,
# so "unsecured" is not "secured".
RISK_WORDS = [
    r"\bsecured (by|on|against|with|over)\b",
    r"\bguarant(ee|ees|eed|or|ors|y|ies)\b",
    r"\bpledg(e|es|ed)\b",
    r"\bmortgag(e|es|ed)\b",
    r"\bcollateral\b",
    r"\bliens?\b",
    r"\bcovenants?\b",
    r"\bpast[ -]due\b",
    r"\boverdue\b",
    r"\barrears\b",
    r"\blate payments?\b",
    r"\bpa(id|ys|ying) late\b",
    r"\bdefault(s|ed)?\b",
    r"\bdisput(e|es|ed)\b",
    r"\blitigation\b",
    r"\blawsuits?\b",
    r"\blegal (claim|claims|action|proceedings)\b",
    r"\bbreach(es|ed)?\b",
    r"\bmaterial uncertainty\b",
    r"\bsignificant doubt\b",
    r"\bmaterial weakness(es)?\b",
    r"\bqualified opinion\b",
    r"\binsolven(t|cy)\b",
    r"\bbankrupt(cy)?\b",
    r"\b(largest|main|biggest) (customer|customers|debtor|debtors)\b",
]
RISK_PATTERN = re.compile("|".join(RISK_WORDS))
# The risk words about payments that are late.
LATE_WORDS = [
    r"\bpast[ -]due\b",
    r"\boverdue\b",
    r"\barrears\b",
    r"\blate payments?\b",
    r"\bpa(id|ys|ying) late\b",
]
LATE_PATTERN = re.compile("|".join(LATE_WORDS))

# "Note 5. " or "5. " in front of a heading or a sentence.
NUMBERING = re.compile(r"(note )?\d+[.:)]? (?=[a-z])")
# A line of only these words names a topic ("Bank facilities and covenants"); it says
# nothing about the company.
TOPIC_WORDS = [
    "and", "or", "of", "the", "other", "bank", "facilities", "facility", "loans", "borrowings",
    "covenants", "covenant", "guarantees", "guarantee", "collateral", "security", "contingent",
    "contingencies", "liabilities", "commitments", "legal", "claims", "proceedings",
    "litigation", "disputes", "past", "due", "overdue", "receivables", "balances", "largest",
    "main", "customers",
]  # fmt: skip

# The amounts at the end of a table row: numbers, what a table writes for "nothing", and
# currency codes between them.
NUMBER = re.compile(r"\(?\d[\d,.]*\)?%?")
NOTHING_SIGNS = ["-", "–", "—", "nil", "none"]
CURRENCIES = ["aed", "usd", "eur", "gbp", "sar", "inr"]

# What one answer shows the model: enough to choose from, and small in the prompt.
MOST_LINES = 6
MOST_LINES_PER_PAGE = 2


# True for a table row whose amounts are all zero: "Overdue receivables   0   -".
def has_only_zero_amounts(text: str) -> bool:
    found_amount = False
    for word in reversed(text.split(" ")):
        if word in CURRENCIES:
            continue
        if word in NOTHING_SIGNS:
            found_amount = True
            continue
        if NUMBER.fullmatch(word) is None:
            break
        if word.strip("(0,.)%") != "":
            return False
        found_amount = True
    return found_amount


def is_heading(text: str) -> bool:
    for word in text.split(" "):
        if word.strip(".,:") not in TOPIC_WORDS:
            return False
    return True


# Small letters, single spaces, and no "Note 5." in front.
def plain_text(line: str) -> str:
    text = unicodedata.normalize("NFKC", line).lower()
    text = " ".join(text.split())
    numbering = NUMBERING.match(text)
    if numbering is not None:
        text = text[numbering.end() :]
    return text


# True for a line, or a claim, about payments that are late.
def is_about_late_payments(line: str) -> bool:
    return LATE_PATTERN.search(plain_text(line)) is not None


def is_risk_line(line: str) -> bool:
    text = plain_text(line)
    if RISK_PATTERN.search(text) is None:
        return False
    if is_heading(text):
        return False
    return not has_only_zero_amounts(text)


# True when a risk phrase starts on one line and ends on the next: "The loan is secured"
# and "by the company's stock."
def is_wrapped_risk(line: str, next_line: str) -> bool:
    first = plain_text(line)
    both = first + " " + plain_text(next_line)
    for match in RISK_PATTERN.finditer(both):
        if match.start() < len(first) < match.end():
            return not is_heading(both) and not has_only_zero_amounts(both)
    return False


# The places of at most `most` texts, in their own order. Late payments are kept before
# any other text: they must not be cut off behind a guarantee.
def places_to_keep(texts: list[str], most: int) -> list[int]:
    late = []
    others = []
    for place, text in enumerate(texts):
        if is_about_late_payments(text):
            late.append(place)
        else:
            others.append(place)
    return sorted((late + others)[:most])


# The risk lines of one page, at most MOST_LINES_PER_PAGE.
def risk_lines_of(page_text: str) -> list[str]:
    page_lines = []
    for line in page_text.splitlines():
        if line.strip() != "":
            page_lines.append(" ".join(line.split()))

    found = []
    for position, line in enumerate(page_lines):
        if is_risk_line(line):
            found.append(line)
            continue
        next_lines = page_lines[position + 1 : position + 2]
        if len(next_lines) == 1 and is_wrapped_risk(line, next_lines[0]):
            found.append(line + " " + next_lines[0])

    kept = []
    for place in places_to_keep(found, MOST_LINES_PER_PAGE):
        kept.append(found[place])
    return kept
