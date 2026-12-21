# Decides what kind of document a PDF is, from the words in its headings. No AI is used.
#
# Why this matters: only financial documents may feed the ratios. A credit policy can
# contain an example "net profit", and that number must never be mixed with the
# company's real figures. Later, the questions-and-answers feature (RAG) may read
# policies and notes, but the calculations never do.

# How many lines at the top of each page count as its heading.
HEADING_LINES = 6

# The words that identify each kind of document. They are looked for in the headings.
# Documents that must never feed the calculations are checked first.
NOT_FINANCIAL = {
    "credit_policy": ["credit policy", "lending policy", "risk policy", "policy manual"],
    "analyst_notes": ["analyst notes", "analyst note", "analyst comments", "credit notes"],
}
FINANCIAL = {
    "balance_sheet": ["statement of financial position", "balance sheet", "financial position"],
    "financial_statement": [
        "statement of profit or loss",
        "profit and loss",
        "income statement",
        "statement of comprehensive income",
        "statement of cash flows",
        "cash flow statement",
        "management accounts",
        "management summary",
        "financial statements",
    ],
    "debt_schedule": [
        "debt schedule",
        "repayment schedule",
        "loan schedule",
        "borrowings schedule",
    ],
    "receivables_ageing": [
        "receivables ageing",
        "receivables aging",
        "ageing report",
        "aging report",
        "age of invoice",
    ],
}


# The first few lines with text on a page, in lower case.
def heading_of(page_text: str) -> str:
    lines = []
    for line in page_text.splitlines():
        line = line.strip()
        if line != "":
            lines.append(line.lower())
        if len(lines) == HEADING_LINES:
            break
    return "\n".join(lines)


# The kinds of document whose words appear in this heading.
def kinds_in(heading: str, kinds: dict[str, list[str]]) -> list[str]:
    found = []
    for kind, words in kinds.items():
        for word in words:
            if word in heading and kind not in found:
                found.append(kind)
    return found


# Decide the kind of one document from the text of its pages.
def classify_document(page_texts: list[str]) -> str:
    not_financial = []
    financial = []
    for page_text in page_texts:
        heading = heading_of(page_text)
        for kind in kinds_in(heading, NOT_FINANCIAL):
            if kind not in not_financial:
                not_financial.append(kind)
        for kind in kinds_in(heading, FINANCIAL):
            if kind not in financial:
                financial.append(kind)

    # A policy or notes page makes the whole file unsafe for the calculations.
    if len(not_financial) > 0:
        return not_financial[0]
    if len(financial) == 1:
        return financial[0]
    # A pack with a balance sheet, a profit and loss and a cash flow is a set of statements.
    if len(financial) > 1:
        return "financial_statement"
    return "unknown"


def is_financial(document_type: str) -> bool:
    return document_type in FINANCIAL
