# UI-02: Knowledge graph on the screen

- **Status:** Approved (2026-12-25). The spec check found 0 High, 3 Medium and 5 Low problems; all are answered in this text, and the build check covers the changes
- **Roadmap item:** Phase 13 (optional extras), the screen that spec 13b left out of scope; asked for by Nilesh on 2026-12-25
- **Branch:** `feat/ui-02-knowledge-graph-screen`
- **Path:** Quick path (size M: no AI code, no new table, no API change)

## Goal

The analyst sees where each ratio comes from as a picture: ratio → figures → pages → files, and can follow one link in either direction. Today this works only through the API, so it cannot be shown in a demo.

## User steps

1. Open a case and choose the new tab "Knowledge graph". Four columns appear: Ratios, Figures, Found on, Files. Lines join what belongs together.
2. Click a ratio, for example "Current ratio". Its two figures, their page and their file stay clear and everything else fades. A panel under the picture, headed by the name of the box, says it in words.
3. Click a file instead: its pages, the figures taken from them and the ratios that use those figures stay clear.
4. In the panel, click "1-balance-sheet.pdf, page 1": the Analysis tab opens with the text of that page.
5. Click the same box again, or "Show everything": the whole picture is clear again.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | A fifth tab "Knowledge graph", between "Credit memo" and "History". It asks `GET /cases/{id}/graph` when it opens, each time it opens, and when another case is chosen while it is open. Only `api/cases-api.ts` calls the API. The code of the tab is loaded later (`@defer`), as for the other tabs | web test |
| R2 | **Columns and boxes.** Ratios: name, value with unit, and "Needs review" or "Within limit" in words (nothing when there is no limit; "Not calculated" when there is no value). Figures: name, and currency with amount, or "Missing" / "Unclear". Found on: file name and page number, and one box "Loan request" when a figure has the edge `from_loan_request`. Files: name, and "Not used for ratios" (`use_for_calculations` false) or "No figures taken" (used, but no page). Every value is the API's own text, only written with thousand separators and two decimals as in the Figures table; nothing is calculated (hard rule 2) | web test |
| R3 | **Order.** Ratios, pages and files keep the API's order. Figures are put in the order in which the ratios use them, so the lines cross less; figures that no ratio uses come last, in the API's order. "Loan request" is the last box of its column | web test |
| R4 | **Lines** for `uses`, `found_on`, `from_loan_request` and `has_page`, each from the middle of one box to the middle of the other. Every column has the same height, cut into one equal slot per box, with the box in the middle of its slot. So a line's ends follow from the number of boxes alone, nothing is measured, and lines stay right at any width. `has_document` is not drawn: every file belongs to the open case. An edge whose box is not on the screen is left out, never drawn to a wrong place | web test on the end points; browser |
| R5 | **Follow the links.** A click on a box marks everything reachable from it towards the files and everything reachable from it towards the ratios (never first one way and then back, so a figure does not mark the other figures of its page). Marked boxes and lines stay clear and the rest fades. The chosen box has `aria-pressed="true"`. A second click, or "Show everything", ends it | web test with exact sets |
| R6 | **In words.** With a box chosen, a panel gives its name, its state, its `problem` if it has one, and one list per kind of linked box: ratios with value, figures with amount and page, pages, "Loan request" (in the pages list), files. So every marked box is also in the panel. A chosen page is in its own pages list, so it can be opened. The panel's content is announced to screen readers. Nothing depends on colour or on seeing the lines | web test |
| R7 | A page in that panel is a button that opens the Analysis tab with that page's text in the existing side panel, with the focus on that page. Closing the side panel puts the focus on the "Documents" heading of that tab, because the button that opened it is on a hidden tab. If the Analysis tab does not have that file in its list (deleted, still loading, failed to load, or added in another window), it says "That page could not be opened. Look for the file in the list.", with the focus on the same heading. It then loads the list again, because the graph can be newer than the list. Asking again for a page whose text failed to load tries again | web test, browser |
| R8 | **Not complete.** When documents are still being read or failed, a note above the picture says how many and that their figures are not in it, in the words of the Analysis tab. While some are still being read, a "Load again" button is shown | web test |
| R9 | **States.** Loading, an error with "Try again" (a 503 shows the API's own sentence), and a case with no documents: a short text saying to upload statements, with no picture. An answer for a case that is no longer open changes nothing | web test |
| R10 | When the picture itself has less than 54 rem of width (a container query, so the case list at the side counts too), the columns stand under each other, without lines, and choosing a box hides what is not linked instead of fading it. No page overflow at 375 px. Light and dark theme. No movement with "reduce motion" | browser |
| R11 | Names from files are shown as plain text, never as HTML | code, web test |

## Edge cases

| Case | What happens |
|---|---|
| A figure two files disagree on (Al Noor's revenue) | "Unclear", with no line to a page. Chosen: its problem names both places, and the ratio that uses it is marked |
| The new loan's payments | Joined to "Loan request", not to a page |
| A ratio without a value | "Not calculated"; the panel gives its `problem` |
| A file of another company | In the Files column with "Not used for ratios" and no lines |
| All documents still being read | The note of R8. The empty text says they are being read, not to upload |
| All documents failed | The note of R8 with the failed count, and the empty text |
| A long file name | Cut with "…" in the box, the whole name in its `title` and in the panel |
| The graph loads again (tab opened again, "Load again", other case) | The chosen box is forgotten |
| The document of a page was deleted a moment ago in another window | If the Analysis tab's list still has the file, the side panel says that the text could not be loaded; if not, the message of R7 shows |
| A case without loan terms | New loan payments is "Missing", still joined to "Loan request" |
| No file ready, some being read and some failed | Both notes, and the text for files being read |

## Shared contract

No API change. The screen uses `GET /cases/{case_id}/graph` (spec 13b, R2 to R4 and R7). The two question addresses (`/graph/ratios/{name}/sources`, `/graph/documents/{id}/ratios`) are not called: the whole graph already holds their answers, and a click must not wait for a request. A web test compares the marked boxes with the answers spec 13b gives for the same questions (its Evals table).

## Out of scope

Moving boxes around, zooming, a graph library, exporting the picture, the graph inside the memo or the Ask panel, loading again by itself while files are being read.

## Evals

Worked out by hand from the sample files and spec 13b's table. The web tests use the real answer for Al Noor (four files) as their fixture, with shortened ids only, and for Dubai Star (statements and notes) as a second one.

| Suite | Case | Expected result |
|---|---|---|
| Web test | Al Noor, choose Current ratio | Total current assets, total current liabilities; 1-balance-sheet.pdf page 1; that file. 5 boxes marked with itself |
| Web test | Al Noor, choose 1-balance-sheet.pdf | Ratios: current ratio, overdue share, debt to equity |
| Web test | Al Noor, choose 4-draft-summary.pdf | Only itself; "No figures taken" |
| Web test | Al Noor, choose Revenue | "Unclear", its problem, net profit margin; no page and no file |
| Web test | Al Noor, choose Loan request | New loan payments; debt service coverage with new loan |
| Web test | Al Noor, choose Total current assets | Current ratio, page 1, its file; not total current liabilities |
| Web test | Dubai Star, each of the six ratios and both files | The pages and ratios of spec 13b's Evals table, case A (overdue share: pages 1 and 3) |
| Web test | Al Noor, figure order | Operating cash flow, interest paid, maintenance spending, principal due, interest due, new loan payments, total current assets, total current liabilities, receivables over 60 days late, trade receivables, short-term debt, long-term debt, total equity, net profit, revenue, total assets, total liabilities |
| Web test | One column of 2 boxes next to one of 4, height 40 | Middles at 10, 30 and at 5, 15, 25, 35 |
| Browser | Al Noor and Dubai Star; 1,440, 900, 768 and 375 px; light, dark | Lines end at their boxes; no page overflow; page button opens the text |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `frontend/src/app/graph/` (`case-graph.ts`, `.html`, `.css`, `graph-layout.ts` and their tests), `api/cases-api.ts`, `app.ts`, `app.html`, `app.spec.ts`, `documents/case-documents.ts` and its test, `results/case-analysis.ts` and `results/document-notes.ts` (the notes of R8, moved out so both tabs share them), `results/ratio-text.ts` (needs only the unit and limits) | nothing | R1 to R11 |
| 2 | README, tracker, `docs/architecture.md`, `CLAUDE.md` (table), screenshots (last) | 1 | The screens match |

## Result

Spec check: 3 Medium, 5 Low, all answered in the text. Build check: 1 Medium (a file deleted in another window) and 4 Low, all fixed. GitHub review (PR 45): 2 findings, both fixed (a failed refresh could remove the list; a failed text was not tried again). Web tests: 273 passed. No backend file changed.
