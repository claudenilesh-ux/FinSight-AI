# Checks that a document belongs to the company of the credit case. No AI is used.
#
# Why this matters: a balance sheet of one company and a cash flow of another give
# ratios that look real but describe nobody. So a document is only used when it names
# the case's company.

import re

# Endings of company names, such as "LLC". They are ignored when comparing names,
# so "Dubai Star Trading LLC" and "Dubai Star Trading L.L.C." are the same company.
LEGAL_ENDINGS = [
    "llc", "fze", "fzco", "fz", "ltd", "limited", "pjsc", "psc", "inc", "plc", "est",
    "co", "company", "corp", "corporation", "group",
]  # fmt: skip

# A company name in a document: a few words that start with capitals and end with a
# legal ending, such as "Al Noor Foods LLC" or "Gulf Steel Industries L.L.C.".
COMPANY_NAME = re.compile(
    r"\b((?:[A-Z][\w&'-]*\s+){0,6}[A-Z][\w&'-]*\s+"
    r"(?:L\.?L\.?C\.?|FZ-?LLC|FZE|FZCO|Ltd\.?|Limited|PJSC|PSC|Inc\.?|PLC|Est\.?))"
    r"(?![\w])"
)


# Make a name easy to compare: lower case, no dots or commas, no legal ending.
# "Dubai Star Trading L.L.C." becomes "dubai star trading".
def simple_name(name: str) -> str:
    text = name.lower().replace("&", " and ").replace(".", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    words = text.split()
    while len(words) > 1 and words[-1] in LEGAL_ENDINGS:
        words.pop()
    return " ".join(words)


# The company names written in a document, each once, in the order they appear.
def find_company_names(text: str) -> list[str]:
    names = []
    for match in COMPANY_NAME.finditer(text):
        # A name can start on the line above, so only keep its last line.
        name = match.group(1).splitlines()[-1].strip()
        if name not in names:
            names.append(name)
    return names


# Compare a document with the case's company.
# Returns "verified", "mismatch" or "unverified", and the company the document names.
def check_ownership(case_company: str, document_text: str) -> tuple[str, str | None]:
    wanted = simple_name(case_company)
    # Spaces at both ends, so "star" does not match inside "starlight".
    padded_text = f" {simple_name(document_text)} "
    if wanted != "" and f" {wanted} " in padded_text:
        return "verified", case_company

    other_companies = find_company_names(document_text)
    if len(other_companies) > 0:
        return "mismatch", other_companies[0]
    return "unverified", None
