"""Rebuild the fictional financial statements: python samples/make_sample.py

Dubai Star is healthy. Its three pages are saved as one file and as three separate files.
Al Noor Foods is weaker, so its ratios need review. Its fourth file contradicts its second.
"""

# Each statement below is a title and a list of rows. Each row is a label and an amount.

from pathlib import Path

import pymupdf

NOTICE = "FICTIONAL SAMPLE. Not a real company. Amounts in AED. Year ended 31 December 2025."

# A healthy company: all of its checked ratios are within the sample limits.
DUBAI_STAR = [
    (
        "Statement of financial position",
        [
            ("Cash and bank balances", "310,000"),
            ("Trade receivables", "640,000"),
            ("Inventory", "450,000"),
            ("Total current assets", "1,400,000"),
            ("Property and equipment", "900,000"),
            ("Total assets", "2,300,000"),
            ("Trade payables", "420,000"),
            ("Short-term loan", "180,000"),
            ("Total current liabilities", "600,000"),
            ("Long-term loan", "700,000"),
            ("Total liabilities", "1,300,000"),
            ("Total equity", "1,000,000"),
            ("Total liabilities and equity", "2,300,000"),
        ],
    ),
    (
        "Statement of profit or loss",
        [
            ("Revenue", "4,200,000"),
            ("Cost of sales", "(2,730,000)"),
            ("Gross profit", "1,470,000"),
            ("Operating expenses", "(820,000)"),
            ("Operating profit", "650,000"),
            ("Finance costs", "(90,000)"),
            ("Profit for the year", "560,000"),
        ],
    ),
    (
        "Statement of cash flows and notes",
        [
            ("Net cash from operating activities", "480,000"),
            ("Interest paid", "(90,000)"),
            ("Maintenance capital expenditure", "(60,000)"),
            ("Principal due", "180,000"),
            ("Interest due", "90,000"),
            ("More than 60 days past due", "48,000"),
        ],
    ),
]

# A weaker company: three of its ratios need review.
AL_NOOR = [
    (
        "Statement of financial position",
        [
            ("Cash and bank balances", "70,000"),
            ("Trade receivables", "500,000"),
            ("Inventory", "310,000"),
            ("Total current assets", "880,000"),
            ("Property and equipment", "620,000"),
            ("Total assets", "1,500,000"),
            ("Trade payables", "480,000"),
            ("Short-term loan", "320,000"),
            ("Total current liabilities", "800,000"),
            ("Long-term loan", "300,000"),
            ("Total liabilities", "1,100,000"),
            ("Total equity", "400,000"),
            ("Total liabilities and equity", "1,500,000"),
        ],
    ),
    (
        "Statement of profit or loss",
        [
            ("Revenue", "3,000,000"),
            ("Cost of sales", "(2,250,000)"),
            ("Gross profit", "750,000"),
            ("Operating expenses", "(570,000)"),
            ("Operating profit", "180,000"),
            ("Finance costs", "(60,000)"),
            ("Profit for the year", "120,000"),
        ],
    ),
    (
        "Statement of cash flows and notes",
        [
            ("Net cash from operating activities", "300,000"),
            ("Interest paid", "(60,000)"),
            ("Maintenance capital expenditure", "(40,000)"),
            ("Principal due", "320,000"),
            ("Interest due", "80,000"),
            ("More than 60 days past due", "75,000"),
        ],
    ),
    (
        "Management summary (draft)",
        [("Revenue", "3,300,000")],
    ),
]


# Create one PDF, with one page for each statement.
def save(path: Path, company: str, pages) -> None:
    with pymupdf.open() as pdf:
        for title, rows in pages:
            page = pdf.new_page()
            page.insert_text((60, 70), company, fontsize=16)
            page.insert_text((60, 92), NOTICE, fontsize=9)
            page.insert_text((60, 130), title, fontsize=13)
            for i, (label, amount) in enumerate(rows):
                # Each row is written 22 points lower than the one before it.
                y = 160 + i * 22
                page.insert_text((60, y), label)
                page.insert_text((420, y), amount)
        pdf.save(path)


# Everything below runs when you start this file. It writes the PDFs next to it.
here = Path(__file__).parent
save(here / "dubai-star-trading-2025.pdf", "Dubai Star Trading LLC", DUBAI_STAR)
for name, page in zip(("balance-sheet", "profit-and-loss", "cash-flow"), DUBAI_STAR, strict=True):
    save(here / f"dubai-star-{name}-2025.pdf", "Dubai Star Trading LLC", [page])
names = ("1-balance-sheet", "2-profit-and-loss", "3-cash-flow", "4-draft-summary")
for name, page in zip(names, AL_NOOR, strict=True):
    save(here / f"{name}.pdf", "Al Noor Foods LLC", [page])
