# 16: Read real-world statements

- **Status:** Approved (2026-12-29, after two spec checks: V1 to V16 and W1 to W6 applied)
- **Roadmap item:** Phase 3, "label synonyms so other wording is understood" (chosen by Nilesh on 2026-12-29)
- **Branch:** `feat/real-statements`

## Goal

FinSight reads statements laid out the way UAE companies really publish them: a Notes column, bare or dated year headings, "in thousands of UAE Dirhams", and other words for the same figure. Before this, each of the first three gave 0 of 16 figures. The rule stays: a figure that is not clear is reported as unclear. A wrong number is worse than no number.

## User steps

1. The analyst uploads `samples/dubai-star-annual-report-2025.pdf`, laid out like a real annual report.
2. The Analysis tab shows the same ratios as for `dubai-star-trading-2025.pdf`, each figure with its file and page.

No screen changes.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **Bare year heading.** A line that holds only years ("2025   2024") is a year heading, when the page also names its date ("as at", "at" or "... ended"; the date's year may be missing). Without a date its amounts are unclear | API test |
| R1a | **Future years are not the statement's.** The statement's year is the latest year that the same document names in "as at", "at" or "... ended"; with "31 December 2024 and 2025" it is 2025. Below a heading whose years are all later (a maturity table "2026 2027 2028") amounts are not read at all, so the balance sheet's 700 still counts; the table ends at the next date or statement title. A document without a date of its own takes the latest year in the case, and later years in it are unclear, because it may be the newer statement, unless a line just above them names repayments ("Maturity of loans"). When only some years are later, they are unclear. Without any date, a heading such as "AED 2025 2024" is read as today | API test |
| R1b | **Different days on the line above.** When the nearest of the 5 lines above a year heading that names a day names two different days ("30 June   31 December", "Period ended 30 June   Year ended 31 December"), the amounts below are unclear. In a range ("from 1 January to 31 December") only the last day counts | API test |
| R2 | **Dated heading.** Two or more dates at the end of a line are year columns: "31 December 2025", "31 Dec 2025", "31-Dec-2025", "31.12.2025", "31/12/2025". In number dates the day comes first and must be above 12. All dates must share one day and month, and that must not contradict the page's own "as at" or "ended" date. Otherwise every amount below is unclear. A refused heading replaces an earlier one, so rows never use old columns | API tests, one per form and per refusal |
| R3 | **The date gives the balance sheet day.** When the page has no "as at" and no "ended" date, a dated heading supplies the day for balance sheet figures, never the length of a period | API test |
| R4 | **Notes column.** A page has a Notes column when "Note" or "Notes" on any line is followed only by heading words (years, dates, currencies, "000", "audited", "unaudited", "restated", "group", "company", brackets) or by nothing, or when "Notes", "Note no." or "Ref" stands in a column of its own. On such a page a row with one value more than there are year columns loses its first value, when it looks like a note number: 1 or 2 digits, optionally with ".1" or ".15", a letter, "(a)" or ",6". When the next value also looks like a note number and another value of the row is at least 10 times as large ("Revenue 5 6 4,200,000"), the row is unclear | API tests |
| R5 | **A note number is never read as money.** On a page with a Notes column, a row with one value, or with as many values as year columns, is unclear when its first value looks like a note number ("Revenue 5"; "Revenue 5 4,200,000" with 2025 left blank). Without a Notes column that we recognise, such a row is unclear too when the next value is at least 10 times as large (100 times on a page that never says "note") | API test |
| R6 | **Units in words.** "in thousands of AED", "AED in thousands", the same with millions, and "UAE Dirhams", "United Arab Emirates Dirhams", "US Dollars", "United States Dollars" and "US$" in place of the code. "UAE Dirhams (AED)" is one currency. A page with an "in thousands of" phrase is unclear when, apart from that phrase, it still names any currency or scale. A page read through words is unclear when it also names SAR, QAR, OMR, BHD, KWD, EUR, GBP, INR or another currency, also in words ("Saudi Riyals", "Euro"). Billions are unclear. A short scale ("UAE Dirhams mn", "US$ k") is unclear, as "AED mn" is. "AED '000" with "UAE Dirhams" in a sentence stays thousands, as today | API tests, one per form and per refusal |
| R7 | **Answers agree with the reader.** `ai/number_check.py` puts the codes in place of the words first, so every unit header of R6 (thousands, millions, short scales) is refused or respected in an answer as its "AED" form is | API tests |
| R8 | **Other wordings** (list below). In one document they count only when none of today's wordings of that figure is there. Across documents every wording counts, so two files that disagree are reported. New wordings of revenue and net profit are read only on a page whose first six lines name a profit and loss or income statement, and not a discontinued operation. "Total shareholders' equity" is not read on a page that names non-controlling or minority interests | API tests, one per wording |
| R9 | **Debt by section.** "Bank borrowings", "Borrowings", "Loans and borrowings", "Interest-bearing loans and borrowings", "Bank loan(s)" and "Term loan(s)" are short-term debt below "Current liabilities" (or "Short-term liabilities") and long-term debt below "Non-current liabilities" (or "Long-term liabilities") on the same page. A section ends at the first line that starts with "total", "net" or another section name (whatever follows), or that has no digit. Blank lines do not end it. Outside a section they are not read | API tests |
| R10 | **Debt is never understated.** For the two debt figures all wordings count together. The figure is unclear when one document shows two differently named lines for it in one year ("More than one line of this debt in ..."), also when the amounts are equal, or two rows with the same new wording on one page; and when its page has another line of borrowing that FinSight cannot place, such as trust receipts, due to banks, murabaha, financing, bills discounted, sukuk or another loan ("... also shows other borrowing"). A line in the other debt's section does not count, except when one debt's own line stands there ("Long-term loan" under "Current liabilities"): then both are unclear. Not counted are repayments, proceeds, interest, costs of loans, loans given ("loans to") and "financing activities". FinSight does not add lines up | API tests |
| R10a | **Negative debt is unclear**, such as an overdraft in brackets inside a cash note | API test |
| R11 | **Dates and periods.** Short month names ("31 Dec 2025", "31 Sept 2025") and "years ended" are read; "half-years ended" is never a full year. A line that is only "At 31 December 2025" gives the balance sheet day when there is no "as at" and all such lines name the same day | API tests |
| R12 | **What changes for files read today:** only the new refusals of R1a, R1b, R4, R5, R10 and R10a, billions (R6), a file whose other wording disagrees with a second file (R8), and a page in dirhams that also names dollars in words (or the reverse). In all of them a number becomes "unclear". Every existing API test and eval keeps its expected value, except the two rows of `test_currency_unit` that expected "In thousands of AED" to be refused. Trends (spec 13a) use the same reader and follow by themselves | full suites |
| R13 | **A thirteenth sample**, `dubai-star-annual-report-2025.pdf`, built by `samples/make_sample.py`; the fixed counts become 13 samples and 43 files | evals |
| R14 | `ENGINE_WORDS` in `agents/page_numbers.py` already covers sales, turnover, loans, borrowings and equity. It also gets "overdraft", "overdrafts", "debtors", "receivable" and "capex", and every wording of R8 is checked, so a percentage about them is never written into a memo | API test |

### Other wordings (R8)

| Figure | Added |
|---|---|
| revenue | turnover, sales, net sales, sales revenue, revenues, net revenue, total revenue |
| net_profit | profit after tax, profit after taxation, net profit after tax, net profit for the year, net income, profit for the period, profit/(loss) for the year, (loss)/profit for the year |
| short_term_debt | short-term / short term loan(s), short-term / short term borrowings, bank overdraft(s), current portion of long-term loan(s), current portion of long-term borrowings, current portion of bank borrowings, current portion of term loan(s) |
| long_term_debt | long-term / long term loan(s), long-term / long term borrowings, non current borrowings, non-current portion of borrowings, non-current portion of bank borrowings |
| total_equity | total shareholders' / shareholder's / owners' / owner's equity |
| trade_receivables | trade debtors, accounts receivable, trade accounts receivable |
| receivables_over_60_days_late | past due more than 60 days, past due over 60 days, over 60 days past due, more than 60 days overdue |
| operating_cash_flow | net cash generated from / provided by / flows from / flow from / flows generated from / inflow from operating activities; net cash generated from/(used in) operating activities; net cash from/(used in) operating activities; net cash (used in)/generated from operating activities |
| interest_paid | finance cost(s) paid, interest expense paid |
| maintenance_spending | maintenance capex |

Spaces around "/" and a curly apostrophe do not matter.

**Left out on purpose**, because they are not surely the same figure: "Trade and other receivables" (a larger total makes the late share look better), "Revenue from contracts with customers" (may be one part of revenue), "Purchase of property, plant and equipment" (all investment, not maintenance), "Finance costs" (a cost, not a payment), "Loss for the year" and "Net cash used in operating activities" (without brackets the sign is a guess).

## Edge cases

- Quarterly columns, or one column dated 30 June and one 31 December: unclear, never mixed.
- "Group" and "Company" columns (2025 2024 2025 2024): two different amounts for one year stay unclear, as today.
- Two years with one amount missing and no Notes column: unclear, as today.
- "31/12/2025" is read; "05/04/2025" is not.
- A page naming UAE Dirhams that mentions "USD 5" is unclear (it was read as USD before).
- A section that starts on one page and goes on over the next: the debt on the second page is not read.
- Another case's documents: unchanged, the reader only gets the pages of its own case.

## Shared contract

No address, field or table changes. New files: `backend/pdf/wordings.py` (labels and sections) and `backend/pdf/headings.py` (column headings and note numbers). `FIGURES` in `pdf/figures.py` keeps today's wordings. The saved analysis (spec 15a) is renewed by itself, because its fingerprint covers `backend/pdf/`.

## Out of scope

- Other currencies (SAR, QAR and so on): a case can only be in AED or USD, so this needs the case form, the database and the answer checks. A separate step.
- Adding several debt lines together, lease liabilities as debt (they are not counted, as today), labels broken over two lines, quarterly columns, single-year statements with a Notes column, two-digit years.
- Correcting a figure by hand (the next item on the list of 2026-12-29).

## Evals

The new sample has Dubai Star's 2025 amounts in thousands, so the ratios are known: 1.89, 1.40, 2.33, 7.50, 0.88 and 13.33.

| Suite | Case | Expected result |
|---|---|---|
| Correctness | the new sample alone | the six ratios above, revenue "4200000", short_term_debt "180000", long_term_debt "700000", needs_review [], warnings 0 |
| Correctness | the new sample with `dubai-star-trading-2025.pdf` | the same ratios: both files agree |
| Edge | Notes column, 2025 left blank: "Notes 2025 2024", "Revenue 5 4,200,000" | revenue null |
| Edge | heading "30 June 2025 31 December 2024" | total_current_assets null |
| Edge | "In thousands of AED" and "AED 2025 2024" on one page | revenue null |
| Edge | "Short-term loan 100" and "Bank overdraft 100" on one page | short_term_debt null |
| Edge | "Bank overdraft 50" and "Trust receipts 900" on one page | short_term_debt null |
| Edge | maturity table "2026 2027 2028" with "Long-term loan 100 200 400" next to a balance sheet with 700 | long_term_debt "700" |
| Edge | "Turnover 200" in one file and "Revenue 100" in another, same year | revenue null |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `evals/*`, `samples/*` | nothing | the new rows fail before the code |
| 2 | `backend/pdf/*`, `backend/ai/number_check.py`, `backend/agents/page_numbers.py`, `backend/tests/*` | 1 | all tests and evals pass |
| 3 | README, tracker, roadmap | 2 | docs match |

## Result

Built as specified. The build verifier found six layouts with a wrong amount, day or currency; R1b, R4 to R8 and R10 above were made stricter for them. The code review found eight more (R1a, R5, R10 and R14 above), each with a test. Evidence and known gaps are in `docs/finsight-ai-progress.md`, "Statements laid out like real annual reports".
