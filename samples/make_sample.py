"""Rebuild the fictional financial statement: python samples/make_sample.py"""

from pathlib import Path

import pymupdf

NOTICE = "FICTIONAL SAMPLE. Not a real company. Amounts in AED. Year ended 31 December 2025."

PAGES = [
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

with pymupdf.open() as pdf:
    for title, rows in PAGES:
        page = pdf.new_page()
        page.insert_text((60, 70), "Dubai Star Trading LLC", fontsize=16)
        page.insert_text((60, 92), NOTICE, fontsize=9)
        page.insert_text((60, 130), title, fontsize=13)
        for i, (label, amount) in enumerate(rows):
            y = 160 + i * 22
            page.insert_text((60, y), label)
            page.insert_text((420, y), amount)
    pdf.save(Path(__file__).with_name("dubai-star-trading-2025.pdf"))
