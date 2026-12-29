# The other words that companies use for our figures, and the lines of borrowing that must
# not be overlooked (spec 16). No AI is used.
#
# pdf/figures.py holds the first list of words, FIGURES. The words here count only when a
# document uses none of those (R8). A wording is added only when it surely means the same
# figure. Left out on purpose: "trade and other receivables", "revenue from contracts with
# customers", "purchase of property, plant and equipment", "finance costs", "loss for the
# year" and "net cash used in operating activities" (see the spec for the reasons).

import re

from pdf.headings import ONE_DATE

OTHER_WORDINGS = {
    "revenue": [
        "turnover",
        "sales",
        "net sales",
        "sales revenue",
        "revenues",
        "net revenue",
        "total revenue",
    ],
    "net_profit": [
        "profit after tax",
        "profit after taxation",
        "net profit after tax",
        "net profit for the year",
        "net income",
        "profit for the period",
        "profit/(loss) for the year",
        "(loss)/profit for the year",
    ],
    "short_term_debt": [
        "short-term loans",
        "short term loan",
        "short term loans",
        "short-term borrowings",
        "short term borrowings",
        "bank overdraft",
        "bank overdrafts",
        "current portion of long-term loan",
        "current portion of long-term loans",
        "current portion of long-term borrowings",
        "current portion of bank borrowings",
        "current portion of term loan",
        "current portion of term loans",
    ],
    "long_term_debt": [
        "long-term loans",
        "long term loan",
        "long term loans",
        "long-term borrowings",
        "long term borrowings",
        "non current borrowings",
        "non-current portion of borrowings",
        "non-current portion of bank borrowings",
    ],
    "total_equity": [
        "total shareholders' equity",
        "total shareholder's equity",
        "total owners' equity",
        "total owner's equity",
    ],
    "trade_receivables": [
        "trade debtors",
        "accounts receivable",
        "trade accounts receivable",
    ],
    "receivables_over_60_days_late": [
        "past due more than 60 days",
        "past due over 60 days",
        "over 60 days past due",
        "more than 60 days overdue",
    ],
    "operating_cash_flow": [
        "net cash generated from operating activities",
        "net cash provided by operating activities",
        "net cash flows from operating activities",
        "net cash flow from operating activities",
        "net cash flows generated from operating activities",
        "net cash inflow from operating activities",
        "net cash generated from/(used in) operating activities",
        "net cash from/(used in) operating activities",
        "net cash (used in)/generated from operating activities",
    ],
    "interest_paid": ["finance cost paid", "finance costs paid", "interest expense paid"],
    "maintenance_spending": ["maintenance capex"],
}

# Lines such as "Bank borrowings" stand under current and under non-current liabilities.
# Only the section tells which debt they are (R9).
SECTION_WORDINGS = [
    "bank borrowings",
    "borrowings",
    "loans and borrowings",
    "interest-bearing loans and borrowings",
    "bank loan",
    "bank loans",
    "term loan",
    "term loans",
]
# The first words of a section, and the debt that stands in it.
SECTIONS = {
    "current liabilities": "short_term_debt",
    "short-term liabilities": "short_term_debt",
    "short term liabilities": "short_term_debt",
    "non-current liabilities": "long_term_debt",
    "non current liabilities": "long_term_debt",
    "noncurrent liabilities": "long_term_debt",
    "long-term liabilities": "long_term_debt",
    "long term liabilities": "long_term_debt",
}
# These end a section of liabilities, also with an amount on the same line.
OTHER_SECTIONS = ("current assets", "non-current assets", "non current assets", "noncurrent assets")
DEBT_FIGURES = ["short_term_debt", "long_term_debt"]

# Words of borrowing. A line with one of them that we cannot place means that the debt
# we did read may not be all of it (R10).
BORROWING = re.compile(
    r"\b(loans?|borrowings?|overdrafts?|financing|murabahah?|ijarah?|trust receipts?"
    r"|bills? discounted|due to (?:a )?banks?|debentures?|sukuk|bonds?|notes payable"
    r"|facilit(?:y|ies)|wakala payables?|tawarruq|musharakah?|mudarabah?|hire purchase"
    r"|(?:islamic|bank|trade|vehicle|asset|(?:long|short)[- ]term) finance"
    r"|revolving credit|commercial papers?|factoring|discounting|discounted bills?"
    r"|cheques? discounted|(?:long|short)[- ]term debts?)\b"
)
# Lines that name borrowing but are not an amount owed.
NOT_OWED = re.compile(
    r"^(?:repayments?|proceeds|settlements?|drawdowns?) "
    # "Interest on bank loans" is a cost. "Interest bearing loans" are owed.
    r"|^(?:interest|finance|profit) (?!bearing|free|based)"
    r"|^(?:interest[- ]bearing|profit[- ]bearing|wakala|mudarabah?|murabahah?) deposits"
    r"|\bloans? (?:to|receivable)\b|\b(?:financing|finance) receivables?\b|financing activities"
)
# "Arrangement costs of loans" and "Loan arrangement costs   9" are costs. "Loans secured by
# a charge   900" and "Loans net of arrangement costs   900" are owed.
IS_COST = re.compile(
    r"^(?!.*\bnet of\b)(?!.*\bsecured\b).*\b(?:costs?|charges?|expenses?|income)"
    r"(?: on [a-z ]+| of [a-z ]+)?\s+[(\d–—-]"
)


# True when a line names borrowing but is not an amount owed.
def is_not_owed(line: str) -> bool:
    return NOT_OWED.search(line) is not None or IS_COST.search(line) is not None


# New wordings of these figures count only on a page headed as a profit and loss (R8).
# In a note, "Sales" may be the sales to one customer.
PROFIT_AND_LOSS_FIGURES = ["revenue", "net_profit"]
PROFIT_AND_LOSS_HEADINGS = [
    "profit or loss",
    "profit and loss",
    "income statement",
    "statement of income",
    "comprehensive income",
]
HEADING_LINES = 6

# With other owners on the page, the shareholders' equity is not the total equity (R8).
OTHER_OWNERS = re.compile(r"non[- ]controlling|minority interest")


# One way to write a line, so that small differences do not matter: lower case, a
# straight apostrophe, a plain hyphen inside a word, no spaces around "/".
def plain(line: str) -> str:
    text = line.strip().lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"(?<=[a-z])[‐‑–—](?=[a-z])", "-", text)
    parts = []
    for part in text.split("/"):
        parts.append(part.strip())
    return "/".join(parts)


# True when the page's first lines name a profit and loss statement.
def is_profit_and_loss(page_text: str) -> bool:
    lines = []
    for line in page_text.lower().splitlines():
        if line.strip() != "":
            lines.append(line)
    heading = "\n".join(lines[:HEADING_LINES])
    # A note about a part of the company that was sold is not the company's statement.
    if "discontinued operation" in heading:
        return False
    for words in PROFIT_AND_LOSS_HEADINGS:
        if words in heading:
            return True
    return False


# The other wordings of a figure that may be read on this page.
def other_wordings(name: str, page_text: str) -> list[str]:
    if name in PROFIT_AND_LOSS_FIGURES and not is_profit_and_loss(page_text):
        return []
    if name == "total_equity" and OTHER_OWNERS.search(page_text.lower()):
        return []
    return OTHER_WORDINGS.get(name, [])


# The section after this line: its debt figure, or None outside the sections.
#   line     the line, written by plain()
#   section  the section before this line
def section_after(line: str, section: str | None) -> str | None:
    if line == "":
        return section
    for words, debt in SECTIONS.items():
        if line.startswith(words):
            return debt
    if line.startswith(("total", "net ")):
        return None
    if line.startswith(OTHER_SECTIONS):
        return None
    # The years of a heading say nothing about the section.
    words = re.sub(rf"{ONE_DATE}|\b20\d\d\b", " ", line, flags=re.IGNORECASE).strip()
    if words == "":
        return section
    # A line without any other digit is another heading, such as "Equity".
    if re.search(r"\d", words) is None:
        return None
    return section


# "Short term loans" and "short-term loan" are the same line of debt.
def same_debt_name(label: str) -> str:
    return label.replace("short term", "short-term").replace("long term", "long-term").rstrip("s")
