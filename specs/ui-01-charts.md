# UI-01: Charts for the figures and ratios

- **Status:** Approved (2026-12-23). The spec check found 1 High, 5 Medium and 4 Low problems; all are answered in this text, and the build check covers the changes
- **Roadmap item:** Outside the phases; asked for by Nilesh on 2026-12-23
- **Branch:** `feat/10-charts`
- **Path:** Quick path (size M: no AI code, no new table)

## Goal

The analyst sees at a glance how the amounts behind the ratios compare, for example cash next to loan payments. A ratio such as "0.80 times" says *that* there is a problem; the picture shows *how big* it is.

## User steps

1. Open a case with read statements. Notes and warnings stay first. Below them, "At a glance" shows the main finding (moved there from the Ratios table, not shown twice) and four charts. The Ratios table follows.
2. Each chart shows a question, the period and currency, the ratios it belongs to with their limit and status, and bars on one shared scale. Every bar and every part has its name and amount in text.
3. When figures are missing or do not fit together, that chart shows the reason instead of bars.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | Python works out every amount in a chart, also sums and differences such as "due later". The web app only turns amounts into bar lengths (hard rule 2) | API test, code |
| R2 | A chart is drawn only when all its figures are found, in one currency, for periods that fit, and break no sanity check: the same checks, in the same function, as the ratios use | API test |
| R3 | A chart that cannot be drawn has no bars and gives the reason in `problem`. `problem` is set only then | API test, web test |
| R4 | The bar with the new loan is left out when the new loan's payments cannot be used. The other two bars stay, and `note` says what is missing and why, so nobody thinks the new loan is covered | API test, web test |
| R5 | All bars of one chart share one scale with one zero line. It runs from the largest sum of negative parts to the largest sum of positive parts of any bar. A negative amount is drawn to the left of zero. `total` is the signed sum, only shown as text | Web test, browser |
| R6 | Every amount is readable as text without a mouse. The bars themselves are hidden from screen readers | Web test |
| R7 | Each chart shows its ratios with value, limit and status, taken from the ratios of the same answer. No limit: no status, and the text "No limit set". No value while bars are drawn: the ratio's own problem | Web test |
| R8 | Light and dark theme, 375 px without page overflow, no movement with "reduce motion" | Browser |
| R9 | Notes and warnings stay above "At a glance" | Web test |
| R10 | Figures, ratios, limits, warnings, and what the agents and the Ask panel use do not change | All existing tests and evals |

## Edge cases

| Case | What happens |
|---|---|
| Only the balance sheet is uploaded | One chart has bars (assets and funding). The other three give their reason |
| A loss | "Net profit" is negative and drawn left of zero |
| Negative cash available | Drawn left of zero |
| Negative equity | Drawn left of zero, in the same bar as the debts. The debts then reach further than the assets, which is the point: the company owes more than it owns |
| Cash of 110 against payments of 100, limit 1.25 | Looks fine in the bars but needs review, so the limit is always written next to the ratio |
| Payments of zero or revenue of zero | The bars are drawn, the ratio line gives the ratio's reason |
| Current ratio known, total assets missing | The chart gives its reason; the ratio stays in the table (intended) |
| Quarter or half-year statements | The period is written on the chart |
| Very small amount next to a large one (below 1.5% of the width) | Drawn as a thin line of 3 px, so it never looks like zero |
| All amounts zero | Bars have no length, nothing is divided by zero |
| Interest or principal written with a minus sign | Counted as a positive payment, as in the ratio |
| Current assets, total assets or liabilities below zero | No bars and the reason, because "due later" would be wrong. Equity may be negative |
| Balance sheet that does not add up | Both bars are drawn as read, with different lengths. The warning at the top already says so |
| Two documents disagree about revenue | The profit chart gives the reason |
| No loan terms on the case, or the loan in another currency | R4 |

## Shared contract

`GET /cases/{id}/analysis` gets one new field, `charts`: always these four, in this order. Amounts are decimal strings.

```
Chart    { name, question, ratios: [ratio names], currency | null, period | null,
           bars: [ChartBar], problem | null, note | null }
ChartBar { name, total, parts: [ChartPart] }
ChartPart{ name, amount }
```

| Chart | Bars (parts) | Ratios |
|---|---|---|
| `cash_and_loan_payments` | `cash_available` (`cash_available`); `payments_now` (`principal`, `interest`); `payments_with_new_loan` (`principal`, `interest`, `new_loan_first_year`) | `debt_service_coverage`, `debt_service_coverage_with_new_loan` |
| `assets_and_funding` | `what_it_owns` (`current_assets`, `long_term_assets`); `debts_and_equity` (`debts_due_within_a_year`, `debts_due_later`, `equity`) | `current_ratio` |
| `late_customer_payments` | `owed_by_customers` (`more_than_60_days_late`, `not_more_than_60_days_late`) | `overdue_share` |
| `sales_and_profit` | `revenue` (`revenue`); `net_profit` (`net_profit`) | `net_profit_margin` |

Labels on the screen are the names with spaces and a capital, like the ratio names. `period` is in words, such as "Year ended 31 December 2025". Amounts are shown in full, never shortened. The questions are "Does its cash cover its loan payments?", "What does it own, and who paid for it?", "How much of what customers owe is late?" and "How much of its sales is left as profit?".

- cash available = operating cash flow + interest paid − maintenance spending (as in the ratio)
- long-term assets = total assets − current assets; debts due later = total liabilities − current liabilities
- not over 60 days late = trade receivables − over 60 days late

## Out of scope

Trends over years (only the latest period is read today), charts inside the memo, a chart library, exporting a chart.

## Evals

Worked out by hand from the sample PDFs.

| Suite | Case | Expected result |
|---|---|---|
| API test | Al Noor, files 1 to 3, AED 500,000, 36 months, 8% | Cash 320,000 (300,000 + 60,000 − 40,000); payments now 400,000 (320,000 + 80,000); with the new loan 588,018.16 (15,668.18 × 12 = 188,018.16 more) |
| API test | Al Noor, files 1 to 3 | Owns 1,500,000 (880,000 + 620,000); funded 1,500,000 (800,000 + 300,000 + 400,000); late 75,000 of 500,000 (425,000 not late) |
| API test | Al Noor, revenue 3,000,000 and 3,300,000 in two files | Profit chart: no bars, a reason that names revenue |
| API test | Dubai Star, one file | Revenue 4,200,000, net profit 560,000; cash 510,000, payments now 270,000 |
| API test | Al Noor, file 1 only | Only `assets_and_funding` has bars |
| API test | New loan without terms; new loan in USD | Two bars and a note |
| API test | Balance sheet in USD and AED; two different year ends; overdue above total receivables | No bars, the same reason as the ratio |
| API test | Operating cash −100, interest paid 20, maintenance 10; principal −50, interest −30 | Cash −90; payments now 80 |
| API test | Current liabilities 800, liabilities 1,700, equity −200, assets 1,500 | Parts 800, 900, −200; total 1,500 |
| API test | Total assets 1,500, liabilities 1,000, equity 400 | Totals 1,500 and 1,400, and the warning |
| Web test | Parts 800, 900, −200 next to 1,500 | Zero at 200 ÷ 1,900; the debts reach 100% |
| Web test | All amounts 0 | All lengths 0 |
| Web test | Amounts 320 and 400 | Bar lengths 80% and 100% |
| Web test | Amounts 300 and −100 | Zero at 25%; 75% to the right, 25% to the left |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `backend/calculations/charts.py`, `figure_checks.py` (the shared checks, moved out of `ratios.py`), `ratios.py`, `validations/results.py`, `backend/tests/test_charts.py` | nothing | R1 to R4, R10 |
| 2 | `frontend/src/app/charts/`, `results/case-analysis.*`, `api/cases-api.ts`, `styles.css` | contract | R3 to R9 |
| 3 | README, `docs/finsight-ai-progress.md`, screenshots (last) | 1, 2 | The screens match |

## Result

Spec check: 1 High, 5 Medium, 4 Low, all answered in the text. Build check: PASS, with 2 Medium (very small amounts were invisible; no test for the drawn lengths) and 3 Low; the Medium ones and the missing API tests are fixed, the rest is in the tracker's known gaps. Tests: API 3,560, web 181. GitHub review (PR 15): 2 findings, both fixed (a negative total gave wrong debts; a very small loss crossed the zero line).
