# 13b: Knowledge graph of a case

- **Status:** Approved (2026-12-24, after two spec checks; the second check's small fixes are applied)
- **Roadmap item:** Phase 13 (optional extras): "Knowledge-graph RAG (company → statement → line item → ratio), benchmarked against plain RAG" (`docs/roadmap.md`, `docs/architecture.md` "Optional extension")
- **Branch:** `feat/13b-knowledge-graph`

## Goal

Some questions an analyst asks need several hops: "Which pages does the current ratio come from?" (ratio → figures → pages → documents) or "Which ratios use a figure taken from this file?" (document → pages → figures → ratios). Plain search (spec 05) finds passages that look like the question; it does not follow these links. A small **knowledge graph** of the case, built in Python from the engine's own analysis, answers them exactly, and an eval compares it with plain search on the same questions.

The graph follows the analysis: a figure is linked only to the place the analysis took it from (its first place in upload order), and a figure that two files disagree on is linked to neither. The existing `/ask` ratio route (spec 06) already cites a ratio's pages; the graph is the general, inspectable form of the same links, built as the roadmap's graph benchmark.

No model is involved: the graph is built and queried in Python, so every amount in it is the engine's (hard rule 2), and only the case's own documents are in it (hard rule 5).

## User steps

1. `GET /cases/{id}/graph` gives the case's nodes and edges.
2. `GET /cases/{id}/graph/ratios/current_ratio/sources` answers "where does the current ratio come from?": its figures with amount, file and page, the documents behind them, and the figures that are missing or unclear.
3. `GET /cases/{id}/graph/documents/{document_id}/ratios` answers "which ratios use a figure taken from this file?".
4. Each answer says how many documents of the case are still being read or failed, so a partial graph is never shown as complete.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **Package** `backend/graph/` (`__init__.py`, `build.py`, `queries.py`), pure Python, no database writes, no model, no new library. `build_case_graph(case_id, analysis: Analysis) -> CaseGraph` builds the graph from the `Analysis` that `analyse_case` returns and from `ratio_rules.RATIOS`. Ratio → figures uses `rag.ratio_answers.figures_of` (no new copy of that walk). | unit tests on hand-built `Analysis` values |
| R2 | **Nodes**, one Pydantic model per kind in `backend/validations/graph.py`, joined by a union on the `Literal` field `kind`; every field of its kind is always present (null when empty), and unknown fields are refused as everywhere. **case** `id, kind, case_id` (id `case:<case id>`). **document** `id, kind, document_id, filename, document_type, use_for_calculations` (id `document:<document id>`), one per `analysis.documents` entry. **page** `id, kind, document_id, filename, page_number` (id `page:<document id>:<page number>`), one per page that a **found** figure points to. **figure** `id, kind, name, status, amount, currency, year, problem` (id `figure:<name>`), one per `analysis.figures` entry, the loan figure (`new_loan_payments`) included. **ratio** `id, kind, name, value, unit, minimum, maximum, needs_review, problem` (id `ratio:<name>`), one per `analysis.ratios` entry. Amounts, values and limits are `Decimal`, so they come out as JSON strings exactly as in `/analysis`. **No document text** (hard rule 4): no page text, no `company_found`, no document-check `problem` (both come from document text). | tests: each kind's exact fields; every amount and value equals the analysis as a string; a planted instruction on a sample page appears in no node |
| R3 | **Edges** `source, target, kind`: `case → document` "has_document"; `document → page` "has_page"; `figure → page` "found_on" (only for a figure with status `found` and a `document_id`, so never the loan figure; an unclear figure has no edge, its `problem` says why); `ratio → figure` "uses", one per name of the rule's `needs`; `figure:new_loan_payments → case` "from_loan_request". No edge points to a missing node. | tests: each kind; no dangling edge; an unclear figure has no `found_on` |
| R4 | **Order** (the same answer every time, no UUID tie-break; mistakes.md): nodes in `KIND_ORDER` = case, document, page, figure, ratio; documents in `analysis.documents` order (upload order); pages by their document's order, then page number as a number; figures in `analysis.figures` order; ratios in `RATIOS` order. Edges in `EDGE_ORDER` = has_document, has_page, found_on, uses, from_loan_request, and within a kind in the order of their source node, then target node, except that a ratio's `uses` edges follow its rule's `needs` order (not figure order). Sorting uses named key functions, no lambdas. | tests: page 10 after page 2; two documents keep upload order; `uses` in needs order |
| R5 | **Query: sources of a ratio** `ratio_sources(graph, ratio_name)` returns the ratio node; its figures in `needs` order, each `name, status, amount, currency, filename, page_number` (nulls when not found); the distinct documents (`document_id, filename`) in document order; and `missing`, the names of figures whose status is not `found`. When the ratio has no value and `missing` is empty (different periods, a bottom amount at or below zero), the ratio node's `problem` gives the reason. An unknown ratio name raises `UnknownRatio`. | tests: current ratio; a ratio with a missing figure; the loan ratio lists `new_loan_payments` with no page |
| R6 | **Query: ratios that use a document** `document_ratios(graph, document_id)` follows document → pages → figures (`found_on`) → ratios (`uses`, reversed) and returns the document node, its figure nodes (in figure order) and the ratio nodes that use at least one of them (in `RATIOS` order). A document not in the graph raises `UnknownDocument`. | tests with exact lists: a balance sheet with trade receivables gives current_ratio, overdue_share, debt_to_equity; a document with no figures gives empty lists |
| R7 | **API** (`backend/routes/graph.py`, added in `main.py`): `GET /cases/{case_id}/graph` → `{case_id, nodes, edges, documents_processing, documents_failed}`; `GET /cases/{case_id}/graph/ratios/{ratio_name}/sources` → `{ratio, figures, documents, missing, documents_processing, documents_failed}`; `GET /cases/{case_id}/graph/documents/{document_id}/ratios` → `{document, figures, ratios, documents_processing, documents_failed}`. Each calls `analyse_case(case_id, session)` as the agents do (its `get_case` gives 404 "Case not found"; `routes/cases.py` does not change), then builds the graph. A ratio name not in `RATIOS` is 404 "Ratio not found". A document of this case that is not in the graph (queued, processing, failed, or ready with no saved pages) is 409 "Document not in the graph"; an id that is not this case's document is 404 "Document not found", also when it belongs to another case (the same answer as one that does not exist). A `document_id` that is not a UUID is 422 (FastAPI). A request body is 422 (`reject_body`). | `test_graph_api.py`: each answer's shape; each 404, the 409 and both 422s; two cases (A's document id under B is 404; B's graph has no leak, as defined in G4) |
| R8 | **Docs**: README section "Knowledge graph of a case (spec 13b)", tracker section with the eval scores (saying plainly that `/ask`'s ratio route already cites these pages), `docs/architecture.md` "Optional extension" line updated. | review |

## Edge cases

- A case with no documents: the case node, figure nodes with status `missing` (and the loan figure), ratio nodes with null values; no document or page nodes.
- A document excluded by its check (another company): its document node (`use_for_calculations: false`) with no pages.
- Two files that disagree on a figure: the figure is `unclear` with no page and no `found_on` edge, so `document_ratios` of either file does not list the ratios that use it; its `problem` names both places.
- Two files that agree: the figure is linked to the first in upload order only.
- Many figures on one page: one page node, shared.

## Out of scope

A graph database, a web screen, an `/ask` route or agent tool that uses the graph, an MCP tool, edges between documents ("note 7 explains line X"), graphs across cases.

## Evals

New rows in the retrieval suite (`evals/retrieval.py`), placed in `MAIN_ROWS` directly after `missing_reranker_model_keeps_the_order` and before `isolation_between_cases` (so before the notes are deleted and before `logs_hold_no_text`). Gold answers in `evals/gold/graph_questions.json`, worked out from the samples by running the engine (spec check, 2026-12-24); the expected page of a figure is its first place in upload order, and the loan figure has none. Case A = `dubai-star-trading-2025.pdf` (stmt) then `dubai-star-notes-2025.pdf`; case B = the four Al Noor files and the Dubai Star notes.

| Question (kind, case) | Target | Expected |
|---|---|---|
| ratio_sources, A | debt_service_coverage | {(stmt, 3)} |
| ratio_sources, A | debt_service_coverage_with_new_loan | {(stmt, 3)}; `new_loan_payments` listed with no page |
| ratio_sources, A | current_ratio | {(stmt, 1)} |
| ratio_sources, A | overdue_share | {(stmt, 1), (stmt, 3)} |
| ratio_sources, A | debt_to_equity | {(stmt, 1)} |
| ratio_sources, A | net_profit_margin | {(stmt, 2)} |
| document_ratios, A | stmt | all six ratios, in `RATIOS` order |
| document_ratios, A | notes | no figures, no ratios |
| document_ratios, B | 1-balance-sheet.pdf | current_ratio, overdue_share, debt_to_equity |
| document_ratios, B | 4-draft-summary.pdf | no figures, no ratios (revenue is unclear) |

The worker confirms each row against the running API before writing it, and `evals/tests/test_graph_gold.py` checks the file's shape (each kind, target and expected answer present; 6 ratio_sources and 4 document_ratios).

| Suite | Case | Expected result |
|---|---|---|
| Retrieval | **G1** the graph answers each golden question through the API | `graph_exact` (share answered exactly) = **1.0**; recorded as `retrieval/graph_exact` (pass mark 1.0); the graph's page recall (1.0) is printed, not recorded |
| Retrieval | **G2** plain search on the six `ratio_sources` questions, written in words ("Which pages does the current ratio come from?"), through `retrieval.search()` (`GET /cases/{A}/search?q=...&k=5&mode=hybrid`, so `logs_hold_no_text` checks them): the `(filename, page)` set of the 5 results | `rag_page_recall` (share of expected pairs in the top 5) printed next to the graph's and recorded as `retrieval/rag_page_recall` with no pass mark (the comparison, not a goal; the gate still flags a drop, which a later search change must accept in `accepted_drops`) |
| Retrieval | **G3** every figure amount and ratio value in `GET /cases/{A}/graph` equals `GET /cases/{A}/analysis`, as strings | all equal (hard rule 2) |
| Retrieval | **G4** isolation: a leak is a node or edge in B's graph whose `id`, `document_id`, `case_id`, `source` or `target` holds case A's id or one of A's document ids (figure and ratio ids are the same in every case by design; filenames are not compared, B holds its own copy of the notes); and A's statement id under B is 404 | 0 leaks; recorded as `retrieval/graph_leaked_nodes` (lower is better, pass mark 0) |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/retrieval.py`, `evals/gold/graph_questions.json`, `evals/tests/test_graph_gold.py` | contract | G1 to G4 fail before the code; `python -m pytest evals/tests` passes |
| 1 | `backend/graph/__init__.py`, `build.py`, `queries.py`, `backend/routes/graph.py`, `backend/validations/graph.py`, `backend/main.py`, `backend/tests/test_graph.py`, `backend/tests/test_graph_api.py` | contract | R1 to R7 pass; full backend suite passes |
| 2 | README, tracker, `docs/architecture.md`, `evals/baseline.json`, `evals/README.md` | 0, 1 | docs match; gate passes |

## Result

Built on `feat/13b-knowledge-graph`, 2026-12-24. Two spec checks; evals first (G1 to G4 failed before the code); one verifier round: PASS, with live API checks (409 for a queued file, 404 across cases, both 422s) and 16 break checks; its three small notes were fixed (two more tests, one README line). Backend 5,595 tests; `evals/tests` 423; eval gate PASS, baseline 109 metrics. Retrieval: the graph answers 10 of 10 gold questions exactly; plain hybrid search finds 4 of 7 expected pages on the same questions; 0 leaked nodes.
