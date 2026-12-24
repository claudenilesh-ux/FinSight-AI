# 13a: Trends over years

- **Status:** Approved (2026-12-24, after three spec checks: S1 to S7, M1 to M6, N1 to N9, P1 and the third check's small notes applied)
- **Roadmap item:** Extras after Phase 12: "trend charts over years" (named as not built in the tracker's Charts section, spec ui-01)
- **Branch:** `feat/13a-trends-over-years`

## Goal

When a statement shows more than one year (a column heading such as "AED 2025 2024 2023"), the analyst sees how each figure moved over those years: the amount of every year, from Python, with its page, and the change from the oldest to the latest year. Today only the latest year is used and the older columns are thrown away.

## User steps

1. The analyst uploads a statement with year columns, such as `samples/dubai-star-profit-and-loss-3-years.pdf`.
2. On the Results tab, under "At a glance", a new "Over the years" block shows one small bar chart per figure that has at least two years: one vertical bar per year, oldest on the left, each labelled with its year and amount, and a line such as "Revenue: up 31.3% from 2023 to 2025".
3. A year that could not be read clearly is not drawn; the block names it ("2024: Different amounts in a.pdf page 1, b.pdf page 2.").
4. The block is shown when `figures` or `skipped_figures` is not empty. A case whose statements show only one year, with nothing skipped, shows no block (no empty frame).

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **One reader for any year.** `backend/pdf/figures.py` gets `read_figure_for_year(name, pages, year: int \| None) -> Figure`. It finds all cells (as `read_figure` does today), works out the latest year as today (`max` of the cells' years, or `None`), keeps the cells whose `cell.year == year`, and also keeps the cells with no year when `year` equals that latest year (this includes `None`). If no cell was found at all it returns `missing` with "Not found in the documents." as today; if cells were found but none is kept, `missing` with "Not found for {year}.". Then steps 4 to 7 of today's `read_figure` run, with one change: step 7 returns `year=year`, the year asked for (today it returns `latest_year`). `read_figure(name, pages)` becomes `read_figure_for_year(name, pages, latest_year)`, so its answers do not change. | the existing figure tests (in `test_analysis.py` and others) pass unchanged; new `test_figures.py`: a page with "AED 2025 2024 2023" and "Revenue 4,200,000 3,800,000 3,200,000" gives 3,200,000 for 2023 with `year == 2023` and a period ending 31 December 2023, and 4,200,000 through `read_figure`; asking for 2022 gives `missing` "Not found for 2022."; a page with only no-year cells gives the same found figure through `read_figure`, and asking it for 2023 gives `missing` |
| R2 | **Trends of a case** (`backend/calculations/trends.py`, `case_trends(pages) -> CaseTrendResult`): for each figure of `FIGURES`, in that order, every distinct non-null year found in its cells (newest first, at most `MOST_TREND_YEARS = 5`), each read with `read_figure_for_year`. A `found` year is a point; an `unclear` year goes into the figure's `skipped` with its problem; a `missing` year is left out silently. A figure whose cells show fewer than two distinct non-null years is left out entirely (no points, no skipped entry), so a one-year case never shows the block. Otherwise: a figure with at least two points goes through R3 and then, if it still has two points, into `figures`, its points oldest first, and every figure's `skipped` entries oldest year first; a figure with fewer than two points but at least one skipped entry goes into `skipped_figures`; a figure with fewer than two points and nothing skipped is left out. | unit tests on hand-built pages; the four Al Noor samples (one year, revenue unclear) give `[]` and `[]`; a one-year page with no period gives `[]` and `[]` |
| R3 | **Same unit, full years** *(changed after the PR 41 review: one year that cannot be compared is skipped on its own, so a newer interim statement no longer hides the full years)*. R3 is checked only when a figure has at least two found points. The reference year is the newest found year whose period passes `is_established` (from `pdf/periods.py`) and, for `measurement == "period"`, has `frequency == "annual"` (`Period` in `backend/validations/results.py`). Each other found year is skipped with its own reason when its period is not established ("The period of this year could not be found."), when a period figure is not a full year ("Not a full year."), or when a balance-sheet figure (`measurement == "point_in_time"`) ends on another day and month than the reference ("Not on the same day of the year as {reference year}."). With no reference year, every found year is skipped with the first reason. If the kept years use different currencies (after the "AED 000" multiplier), the figure gets no points and its `skipped` is exactly `[{"year": null, "problem": "Years use different currencies, so they are not compared."}]` (mistakes.md: same unit, same period, before combining). | unit tests: an AED page and a USD page for two years; a quarter next to a year (the quarter skipped); a newer quarter next to three full years (the three years drawn, the quarter skipped); two years whose page names no period (both skipped); a balance sheet "As at 31 December 2025" with "AED 2025 2024" gives a `total_equity` trend with two points; "As at 30 June 2025" against a 31 December 2024 column skips 2024 |
| R4 | **The change, from Python.** `change` compares the oldest and the latest point: `percent = ((latest - oldest) / abs(oldest) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)` (ties away from zero), returned as a string ("31.3"; a rounded zero is always "0.0", never "-0.0"); `direction` compares the unrounded amounts: "up", "down" or "flat" (equal amounts). When the oldest amount is 0, `percent` is null and `direction` still says up, down or flat. A negative oldest amount uses its absolute value, so a loss of 100 that becomes a loss of 50 is "50.0" up (mistakes.md: minus a minus). | unit tests: 3,200,000 to 4,200,000 is "31.3" up (31.25 exactly, so half-up matters); 4,200,000 to 3,200,000 is "-23.8" down; 0 to 5 is null up; -100 to -50 is "50.0" up; equal is "0.0" flat; 1,000,000 to 1,000,100 is "0.0" up; 1,000,000 to 999,900 is "0.0" down |
| R5 | **Endpoint** `GET /cases/{case_id}/trends`. Steps 3 and 4 of `analyse_case` (choosing the ready documents, loading their pages and keeping only those that pass `check_document`) move into `usable_case_pages(session, case: CaseRow) -> CasePages` in `backend/routes/cases.py`, where `CasePages` is a dataclass with `pages`, `checks` (the `DocumentCheck` list `analyse` and `Analysis.documents` need), `documents_processing` and `documents_failed`; it uses `case.company_name` for `check_document` and keeps today's rule that skips a document with no saved pages. Each route calls `get_case` first (the 404); `analyse_case` and the trends route both call it, so excluded documents and other cases never count (hard rule 5). Answers 200 with the shared contract, 404 for an unknown case, 422 for a request body (`dependencies=[Depends(reject_body)]`); query parameters are ignored, as on `/analysis`. | `test_trends_api.py`: the contract for the 3-year sample; `[]` for 2025-only files; 404; 422 with a body; two cases (B's trends stay empty after A's upload and the other way round); a document of another company is not used; every existing `analyse_case` test still passes |
| R6 | **Web**: `api/cases-api.ts` gets `CaseTrends` types and `getCaseTrends(caseId)`; a new `charts/figure-trends.{ts,html,css,spec.ts}` component draws one plain HTML/CSS vertical bar chart per figure (no chart library, like spec ui-01). Its bar heights come from its own pure function `trendBarHeights(amounts)` (the existing `charts/bar-lengths.ts` is horizontal): heights scaled to the largest absolute amount of that figure, a negative amount drawn below a zero line, every non-zero bar at least 2 px so a small amount stays visible, a zero amount a 1 px line on the zero line. Each bar is labelled with its year and its amount formatted with Angular's `DecimalPipe` `'1.0-2'` (formatting only). The change line: "Revenue: up 31.3% from 2023 to 2025", "Revenue: down 23.8% from 2023 to 2025" (the percent without its "-"), "Revenue: up from 0 in 2023 to 2025" (null percent), "Revenue: unchanged from 2023 to 2025" (flat). Figure names use `titleOf` from `frontend/src/app/results/ratio-text.ts` ("net_profit" becomes "Net profit"). Skipped years are listed under the chart ("2024: <problem>", or only the problem when the year is null); `skipped_figures` are listed under the block the same way. "N documents are still being read" / "N documents failed" are shown under the block as on the Results tab. Placed in `results/case-analysis` under "At a glance"; shown only when `figures` or `skipped_figures` is not empty; it reloads when the documents change, after the document list (mistakes.md: list first, then the results that depend on it). Light and dark themes; no page overflow at 375 px. | `figure-trends.spec.ts`: bar heights reach the DOM for a zero, a tiny and a negative amount (mistakes.md); the 2 px minimum; no block for empty lists; a block with only `skipped_figures`; each change wording; the skipped line; the processing line; `case-analysis.spec.ts`: a failed load shows "Trends could not be loaded"; the verifier's browser check at 1280 and 375 px |
| R7 | **Sample**: `samples/make_sample.py` puts its writes under `if __name__ == "__main__":` and gains `save_years(path, company, title, years, rows)` that draws, above the first row's y, a column heading as one line with a row label before the years (exactly `AED` at x=60 and `2025`, `2024`, `2023` at the same x positions as the three amount columns, for example 330, 420, 500) and one row per label with three amounts. It builds `dubai-star-profit-and-loss-3-years.pdf` with the values in the Evals table, saved with `no_new_id=True`. Running the script may rewrite the other samples with new bytes; only the new PDF and the script are committed (`git status samples/` is checked before the commit). Its notice is "FICTIONAL SAMPLE. Not a real company. Amounts in AED. Year ended 31 December 2025, with comparatives for 2024 and 2023." (singular "Year ended", so `read_page_period` gives annual periods). The 2025 column equals today's 2025 profit and loss amounts, so the latest figures and ratios of a case that also holds the 2025 files do not change. | new `backend/tests/test_samples.py`: loads `samples/make_sample.py` with `importlib.util.spec_from_file_location` (it is not on the backend import path, and the `__main__` guard keeps it from writing), builds the page into `tmp_path` with `save_years` (no other sample is rewritten), checks `read_page_period` gives frequency "annual" ending 31 December 2025, and `find_cells("revenue", page)` gives years [2025, 2024, 2023] with 4,200,000 / 3,800,000 / 3,200,000 |
| R8 | Nothing about ratios changes: ratios still use the latest year only. No model is involved; numbers come from Python (hard rule 2). | the full suite and the eval gate pass; the new correctness case equals the 2025 case (see Evals) |
| R9 | **A twelfth sample.** The hard-coded sample counts follow the new file: `evals/red_team.py` `NO_HIDDEN_TEXT_FILE_COUNT = 42` (RT11 docstring "12 samples … (42 files)" and the comments that name 11 or 41), `evals/tests/test_red_team_catalogue.py` (42 and 12), `evals/README.md` (line 186: 12 samples, 42 files; and the `hidden_text_false_flags` row: 42 files) and `backend/tests/test_hidden_text.py` (lines 819 and 820: the comment, the count 12 and the assert message). | `python -m pytest evals/tests`, the red-team eval and the backend suite pass |

## Edge cases

- Only one year anywhere: `figures` `[]`, `skipped_figures` `[]`.
- A figure with "2025 2024" on one page and a different 2024 amount on another page: 2024 is skipped ("Different amounts in ..."), 2025 alone is one point, so the figure goes to `skipped_figures` with its 2024 entry.
- More than 5 years: only the 5 newest.
- A year column with "(120,000)": a negative point.
- A page that names no period, or a quarter: R3's skipped entry.
- A document of another company, or excluded by its check: never used.
- Another case's documents: never used (case isolation test with two cases).
- A case with no ready document: both lists `[]`, with the counts of documents being read or failed.

## Shared contract

`GET /cases/{case_id}/trends` → 200

```json
{
  "figures": [
    {
      "name": "revenue",
      "currency": "AED",
      "points": [
        {"year": 2023, "amount": "3200000", "document_id": "uuid", "filename": "dubai-star-profit-and-loss-3-years.pdf", "page_number": 1},
        {"year": 2024, "amount": "3800000", "document_id": "uuid", "filename": "dubai-star-profit-and-loss-3-years.pdf", "page_number": 1},
        {"year": 2025, "amount": "4200000", "document_id": "uuid", "filename": "dubai-star-profit-and-loss-3-years.pdf", "page_number": 1}
      ],
      "change": {"from_year": 2023, "to_year": 2025, "percent": "31.3", "direction": "up"},
      "skipped": []
    }
  ],
  "skipped_figures": [{"name": "net_profit", "skipped": [{"year": 2024, "problem": "Different amounts in a.pdf page 1, b.pdf page 2."}]}],
  "documents_processing": 0,
  "documents_failed": 0
}
```

Amounts are `Decimal` as strings without an exponent, after the unit multiplier, as in the analysis. `percent` is a string or null; `direction` is "up", "down" or "flat". `SkippedYear.year` is an int or null (null when the problem concerns all years, R3). Pydantic models in `backend/validations/trends.py` (`TrendPoint`, `TrendChange`, `SkippedYear`, `FigureTrend`, `SkippedFigure`, `CaseTrends`), `extra="forbid"`. No table change, no migration.

## Out of scope

Ratios over years, a forecast, quarters as points, a model explaining the trend, editing a year by hand.

## Evals

Sample `dubai-star-profit-and-loss-3-years.pdf` (amounts in AED):

| Row | 2025 | 2024 | 2023 |
|---|---|---|---|
| Revenue | 4,200,000 | 3,800,000 | 3,200,000 |
| Cost of sales | (2,730,000) | (2,500,000) | (2,150,000) |
| Gross profit | 1,470,000 | 1,300,000 | 1,050,000 |
| Operating expenses | (820,000) | (760,000) | (700,000) |
| Operating profit | 650,000 | 540,000 | 350,000 |
| Finance costs | (90,000) | (95,000) | (100,000) |
| Profit for the year | 560,000 | 445,000 | 250,000 |

From these rows `FIGURES` reads only `revenue` and `net_profit` ("profit for the year").

| Suite | Case | Expected result |
|---|---|---|
| Correctness (`evals/end_to_end.py`, API story) | Case with only the 3-year file | `figures` holds exactly `revenue` and `net_profit`, in that order; revenue points 3,200,000 / 3,800,000 / 4,200,000, change "31.3" up 2023 to 2025; net profit 250,000 / 445,000 / 560,000, change "124.0" up; every point cites page 1 of the file; `skipped_figures` `[]` |
| Correctness (`evals/correctness.json`, literal row) | Upload `["dubai-star-profit-and-loss-3-years.pdf"]` with `NEW_CASE` | ratios `net_profit_margin` "13.33" and the other five `null`; figures `{"revenue": "4200000", "net_profit": "560000"}`; `needs_review` `[]`; `warnings` as a case holding only `dubai-star-profit-and-loss-2025.pdf` (the worker checks the number with `NEW_CASE` before the code and writes it here) |
| Correctness (`evals/correctness.json`, literal row) | The 3-year file plus the 2025 balance sheet, profit and loss and cash flow | the same ratios as the existing "three PDFs" row (2.33 / 1.89 / 1.40 / 7.50 / 0.88 / 13.33), the same two figures, `needs_review` `[]`, the same `warnings` as that row |
| Correctness (`evals/end_to_end.py`) | The 3-year case and a 2025-only case | for each figure the same status, amount, currency, year and period, and the same ratio values (compared in Python) |
| Edge (`evals/end_to_end.py`) | Case with the 2025-only files; case with the four Al Noor files | `figures` `[]`, `skipped_figures` `[]` each |
| Edge (`evals/end_to_end.py`) | Case A with the 3-year file, case B with the 2025 files | B's trends stay empty; A's unchanged after B's upload |

The screen (three bars labelled 2023, 2024, 2025 and "up 31.3% from 2023 to 2025") is checked in the verifier's browser step and the screenshot, not in an eval story.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/end_to_end.py`, `evals/correctness.json`, `evals/red_team.py`, `evals/tests/test_red_team_catalogue.py`, `evals/README.md`; `evals/baseline.json` at the end | nothing for the stories, tasks 1 and 2 for the baseline update (task 0 does not build the sample: its stories fail before the code because the endpoint and the file are missing) | the new stories fail before the code; `python -m pytest evals/tests` passes once the sample exists |
| 1 | `backend/pdf/figures.py`, `backend/calculations/trends.py`, `backend/validations/trends.py`, `backend/routes/trends.py`, `backend/routes/cases.py`, `backend/main.py`, `samples/make_sample.py` and the new sample, `backend/tests/test_figures.py`, `backend/tests/test_trends.py`, `backend/tests/test_trends_api.py`, `backend/tests/test_samples.py`, `backend/tests/test_hidden_text.py` (lines 819 and 820 only) | contract | R1 to R5, R7, R8 tests pass |
| 2 | `frontend/src/app/api/cases-api.ts`, `frontend/src/app/charts/figure-trends.{ts,html,css,spec.ts}`, `frontend/src/app/results/case-analysis.{ts,html,css,spec.ts}`, `frontend/src/app/documents/case-documents.spec.ts` (it renders the results, so it answers the new trends request) | contract | R6 tests pass, build ok |
| 3 | README, tracker, `docs/screenshots/trends.png` | 1, 2 | docs match the behaviour |

## Result

- Spec checks: three (first S1 to S7 and M1 to M6, second N1 to N9, third P1 plus small notes).
- Amended during the build (same commit as the code): R4 never returns "-0.0"; R1's existing tests live in `test_analysis.py`; task 2 also answers the trends request in `case-documents.spec.ts`.
- Verifier: PASS, no serious findings (8 break checks, browser at 1280 and 375 px in both themes).
- Pull request and review: see the tracker.
