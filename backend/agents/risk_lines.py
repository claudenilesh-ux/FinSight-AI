# Finds document lines that may be credit risks, with fixed words and no model.
#
# Why: a review may say "no credit risks" only when that is true. A model once opened two
# pages that name a guarantee and a covenant and still handed in an empty list (Gemini
# rerun, 2026-12-25). So an empty list is accepted only when Python finds none of these
# words on the case's pages (submit_risks in agents/tools.py).
#
# The words can only stop a "no risks" answer. They never add a risk to a memo: the risk
# analyst decides what to quote.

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

# "Note 5. Bank facilities and covenants" only names a topic.
NOTE_HEADING = re.compile(r"note \d+[.:)]? ")
NUMBER = re.compile(r"\d[\d,.]*")
# What a table writes for "nothing".
NOTHING_SIGNS = ["-", "–", "—", "nil", "none"]

# What one answer shows the model: enough to choose from, and small in the prompt.
MOST_LINES = 6
MOST_LINES_PER_PAGE = 2


# True for a table row whose amounts are all zero: "More than 60 days past due   0".
#   after  the text of the line behind the risk word
def has_only_zero_amounts(after: str) -> bool:
    if after.strip() in NOTHING_SIGNS:
        return True
    numbers = NUMBER.findall(after)
    if len(numbers) == 0:
        return False
    # Words behind the risk word mean a sentence, not a table row.
    if re.search(r"[a-z]", after) is not None:
        return False
    for number in numbers:
        if number.strip("0,.") != "":
            return False
    return True


def is_risk_line(line: str) -> bool:
    text = unicodedata.normalize("NFKC", line).lower()
    text = " ".join(text.split())
    if NOTE_HEADING.match(text) is not None:
        return False
    match = RISK_PATTERN.search(text)
    if match is None:
        return False
    return not has_only_zero_amounts(text[match.end() :])


# The risk lines of one page, at most MOST_LINES_PER_PAGE.
def risk_lines_of(page_text: str) -> list[str]:
    lines = []
    for line in page_text.splitlines():
        if len(lines) == MOST_LINES_PER_PAGE:
            break
        if is_risk_line(line):
            lines.append(" ".join(line.split()))
    return lines
