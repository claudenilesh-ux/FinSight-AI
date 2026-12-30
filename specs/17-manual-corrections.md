# 17: Correct a figure by hand

- **Status:** Approved (2026-12-30, after one spec check; its 11 findings are applied below)
- **Roadmap item:** the item after spec 16 ("Correcting a figure by hand"), chosen by Nilesh on 2026-12-30
- **Branch:** `feat/17-manual-corrections`

## Goal

An analyst can fill in or correct one figure by hand, with a reason. Today a company with two loans in one section stays "unclear", and figures that published statements often leave out (maintenance spending, principal and interest due) block both cash-cover ratios for good. A figure entered by hand is always shown as such: on the screen, in answers, in the graph and in the memo.

## User steps

1. In "Figures used" on the Analysis tab, every figure read from documents has a button: "Enter" when it is missing or unclear, "Correct" when it was found.
2. A window opens. It says what the documents gave, and asks for the currency, the amount, the date and a reason.
3. After "Save", the ratios, charts and warnings are worked out again. The figure's source says "Entered by the analyst", with the reason and what the documents said. Each ratio that uses it says so.
4. "Edit" opens the window again. "Use the documents again" removes the correction.
5. The History tab shows both actions.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **Save.** `PUT /cases/{case_id}/corrections/{figure_name}` saves a correction for one of the 16 names in `FIGURES` and answers 200. Any other name, `new_loan_payments` included, is 404 "Figure not found"; an unknown case is 404 "Case not found" | API test |
| R2 | **Input rules** (else 422, nothing saved): `amount` at most 18 digits, 2 of them decimals; below zero only for `net_profit`, `total_equity` and `operating_cash_flow`; `currency` AED or USD; `period_end` a date from 2000-01-01 to 2099-12-31; `reason` 3 to 500 characters after trimming, without NUL or lone surrogates, at least 3 of them visible; no unknown fields. Payments are entered without a minus sign, and the message for a refused minus says so. Zero is allowed: "no maintenance spending" is a real answer | API test per rule |
| R3 | **It replaces what was read.** The figure is `found` with the entered amount and currency, `year` = the year of `period_end`, no document and no page, and `correction` = `{reason, created_at, read}`, where `read` is the figure exactly as the documents gave it. A balance sheet figure is measured on `period_end`; every other figure covers the full year ended on that day. The code is in `calculations/corrections.py`, so the saved analysis notices a changed rule | API test |
| R4 | **Same checks as any figure.** Currency, year, period, inconsistency and balance checks treat it as a figure from a document. Until now "no document" meant "the new loan" in these checks; they must look at the name `new_loan_payments` instead. So a correction for 2024 next to figures of 2025 gives no ratio, and overdue receivables above the receivables give no ratio | API tests |
| R5 | **Always visible.** `Analysis.warnings` gets one line: "Entered by the analyst, not read from the documents: short term debt, principal due. Check the reasons under Figures used." Each ratio has `entered_figures`, the names it needs that were entered by hand. The reason is never put in a warning, a prompt or a log line | API test |
| R6 | **Answers and memos say so.** A ratio answer (spec 06) with such a figure adds "It uses figures entered by the analyst, not read from a document: ...". In a memo `{figure:x}` becomes "AED 350.00 (entered by the analyst)". Python adds its own citation to such a claim, "Entered by the analyst: short term debt", which counts as the claim's citation, so no page is needed; in an agent's claim every other word still needs a source; a page that an older draft cites stays next to it for the claim's other words. The label of a cited ratio becomes "Ratio: debt to equity (uses figures entered by the analyst)"; the memo's notes get the same sentence as the warning, without its last part. They are part of the text that is hashed, so a memo opened before a correction cannot be approved unread. The agents' `get_figures` leaves the figure out, because it has no page to cite; `get_ratios` and the MCP server's `get_ratios` name the entered figures of each ratio. Under an AI explanation the screen adds them to the sources | API tests |
| R7 | **Undo.** `DELETE` on the same address removes the correction (204); without one it is 404 "Correction not found". The figure is read from the documents again. It takes no body | API test |
| R8 | **Nothing is lost.** A correction is never changed or deleted: a new one, or an undo, sets `removed_at` on the old row. The database allows one active correction per case and figure. Two saves at once: the last one counts, neither gives a 500 | API test, two threads |
| R9 | **History.** `figure_corrected` with detail "short_term_debt: AED 350.00" and `correction_removed` with detail "short_term_debt", saved together with the change. A refused request writes no event | API test |
| R10 | **Saved analysis (spec 15a).** The ids of the active corrections are in the fingerprint, so a save or an undo is never answered with an older analysis. The active corrections are read once per request, and the same list goes into the fingerprint and the calculation (else an undone correction could come back) | API test with the cache on |
| R11 | **Case isolation** (hard rule 5). A correction only changes its own case | API test |
| R12 | **Trends stay as printed.** "Over the years" shows only what the statements say. When a shown figure was entered by hand, a note there says that entered figures are not included | web test |
| R13 | **Graph.** `FigureNode` and `SourceFigure` get `entered_by_analyst`; the figure has no page link, and its box says "By hand" | API and web test |
| R14 | **Screen.** Works by keyboard, in light and dark, and at 375 px without overflow. The date starts with the end date most of the other figures have; the amount has a hint to write it in full, not in thousands. A failed save keeps the window open with a message and everything typed. The date is labelled "As at" for a balance sheet figure and "Full year ended" for the others, with a hint that only full-year amounts can be entered. "First year" and "Calculated from the loan amount..." are shown only for the new loan. A save or an undo loads the results again, removes a shown explanation and drops one that is still being written | web tests, browser |
| R15 | **Without corrections nothing changes**: every existing test and eval keeps its value | full suites |

## Edge cases

- A newer document is uploaded later and reads the figure clearly: the correction still counts, and the source line shows what the documents now say. The warning stays.
- The newer document is for another year: the ratios are not calculated and say that the years differ (R4).
- A correction equal to the amount read: allowed (it confirms the figure). Payments printed as (90) are entered as 90; the ratios use both the same way.
- 28 February 2024 as `period_end`: no error. The reader has the same bug with "year ended 28 February 2024" (the start date became 29 February 2023, a 500), fixed here in `start_of_period`: when the start day does not exist, the period starts on the first day of the next month (1 March 2023). The same for "six months ended 30 August 2025" and "three months ended 30 May 2025" (both 1 March 2025).
- A correction before any document: saved, but the screen shows results only once there is a document.
- An agent run is going on: like an upload during a run, later steps see the new figures.
- An approved memo: its text is frozen and does not change.

## Shared contract

```
PUT /cases/{case_id}/corrections/{figure_name}
  {"amount": "350.00", "currency": "AED", "period_end": "2025-12-31", "reason": "Bank loan 300 + overdraft 50, note 12"}
  200 {"figure_name", "amount", "currency", "period_end", "reason", "created_at"}
DELETE /cases/{case_id}/corrections/{figure_name}   204
```

Table `figure_corrections`: `id`, `case_id` (foreign key, cascade), `figure_name`, `amount` numeric(18,2), `currency`, `period_end`, `reason`, `created_at`, `removed_at`; checks on currency and reason length; unique index on (`case_id`, `figure_name`) where `removed_at` is null. The migration also adds the two words to the audit log's action check. Downgrade keeps the history: the old check is added as NOT VALID, because events cannot be deleted.

`Figure.correction` (null when read from a document), `Ratio.entered_figures` (empty list), a memo citation of kind `figure`.

## Out of scope

Adding debt lines up automatically; linking a correction to a page; a figure for several years; a screen with earlier corrections (they are kept in the table); accepting an excluded document; other currencies.

## Evals

New key `corrections` in the JSON suites: the bodies to PUT after the uploads, by figure name.

| Suite | Case | Expected result |
|---|---|---|
| Correctness | made-up balance sheet with "Short-term loan 100", "Bank overdraft 50", "Long-term loan 200", "Total equity 500"; correction short_term_debt 150 | debt_to_equity "0.70" ((150 + 200) ÷ 500), warnings 1 |
| Correctness | made-up cash flow (operating 900, interest paid 100) without the three other figures; corrections maintenance_spending 200, principal_due 300, interest_due 100 | debt_service_coverage "2.00" ((900 + 100 − 200) ÷ 400) |
| Edge | the same balance sheet, correction dated 31 December 2024 | debt_to_equity null, short_term_debt "150" |
| Edge | the same balance sheet, correction in USD | debt_to_equity null, short_term_debt "150" |
| Edge | receivables 100, correction overdue 150 | overdue_share null |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `evals/run.py`, `evals/*.json`, `evals/README.md` | nothing | the new rows fail before the code |
| 2 | `backend/*` | 1 | R1 to R11, R13 |
| 3 | `frontend/*` | 2 | R12 to R14 |
| 4 | README, tracker, roadmap, architecture, screenshots | 3 | docs match |

## Result

Built as specified. The build verifier found one serious problem (R6: the words around an entered figure were not checked in an agent's claim) and one in R14 (a save during loading); both are fixed, with four smaller ones. Task 1's rows were written together with the code, so they were not seen failing first. Evidence and known gaps are in `docs/finsight-ai-progress.md`, "Correct a figure by hand".
