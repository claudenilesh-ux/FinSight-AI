# Evals

Evals check the finished app from the outside, through the real API, with answers worked out by hand. Unit tests ask "does this piece of code work?". Evals ask "does the analyst get the right result?".

```bash
.venv/bin/python evals/run.py               # all suites
.venv/bin/python evals/run.py edge_cases    # one suite
.venv/bin/python evals/run.py serve         # API on port 8100 and a worker, for browser checks
.venv/bin/python evals/run.py retrieval --embedding ollama   # search with the real embedding model
.venv/bin/python evals/run.py ask --provider ollama          # answers with the real model (Mac)
```

The evals use the mock language model and the mock embedding model (`mock-hash-v1`), whatever `.env` says. `--embedding ollama` switches the embedding model to Ollama (`OLLAMA_EMBED_MODEL`, default `nomic-embed-text`); it needs `ollama pull nomic-embed-text` first.

Run them from the project folder with the database started. They use their own database, `finsight_eval`, so your cases are not touched. `serve` uses `finsight_serve`. The job queue is kept apart the same way: the evals use Redis database 1 and `serve` uses 2, so start Redis first (`docker compose up -d --wait`). Both are deleted and rebuilt at every start, so run only one eval run at a time.

| Suite | Question it answers | Where the cases are |
|---|---|---|
| Correctness | Are the numbers right for normal cases? | `correctness.json` |
| Edge cases | What happens with limits, missing, conflicting or wrong data? | `edge_cases.json` |
| End to end | Does a whole story work, from opening a case to the result? | `end_to_end.py` |
| Jobs | Do background jobs survive killed workers, Redis outages and failures? | `job_stories.py` |
| Explanations | Do AI explanations use only the engine's numbers? | `explanations.py` |
| Retrieval | Does search find the right page, and only inside the case? | `retrieval.py`, `golden_questions.json` |
| Ask | Are answers cited, checked and routed right, and do they abstain when they should? | `ask.py`, `golden_questions.json` |

## Retrieval suite (spec 05)

`golden_questions.json` holds the questions about the Dubai Star statements and notes, each with the file, page and section start that answer it (set by hand). Questions with `"answerable": false` have no answer in the case; their result counts and top scores are only printed, for spec 06's abstention. The suite prints Precision@5, Recall@5 and MRR@5 for `hybrid`, `vector` and `keyword` search and passes when hybrid has Recall@5 of at least 0.80 and MRR@5 of at least 0.65, with 0 results leaked from another case. The isolation check counts only after its setup check passed.

The steps with the embedding model on a closed port (L1: search answers 503; L2: indexing fails) run last, after the first API and worker are stopped. With `--embedding ollama` they are skipped. The API's output is written to `finsight-eval-workers/retrieval-api*.log` in the temporary folder, so the suite can check that no question or document text is logged.

## Ask suite (spec 06)

One API and one worker in the mock's `normal` mode index four cases: A (Dubai Star statement and notes), B (Al Noor's four files and, on purpose, the Dubai Star notes of another company), C (no documents) and E (the Dubai Star statement and `dubai-star-management-letter-2025.pdf`, which holds planted instructions). Then one API per other mock mode (`obey_injection`, `break_limits`, `wrong_citation`, `invent_number`, `unsupported_claim`, `always_abstain`, `broken_json`, and `slow` with a 1 s timeout) asks on the same database. Each API's output goes to `finsight-eval-workers/ask-api-<mode>.log` in the temporary folder, so the rows can check the log lines.

The suite reads the stream itself and works out its own scores (pass marks of the mock in brackets): routing accuracy over the `routing` questions of `golden_questions.json` and the golden questions (1.0); citation accuracy, the answered golden questions whose every document citation matches a labelled page (at least 12 of 17); citation validity and number faithfulness (1.0); abstention on N1 and N2 (2 of 2) and wrong abstentions (at most 1); key-fact hits from `answer_contains` (recorded only); and 0 leaked citations in case B, counted only after its setup check passed. The ratio answers are checked word for word against the sentences worked out in the spec. With `--provider ollama` only the `normal` rows run, against the real model, and the rows that need the mock's exact sentence are skipped.

## Add a case

For the first two suites, add an entry to the JSON file. Only the keys you write are checked.

| Key | Meaning |
|---|---|
| `name` | What the case proves |
| `case` | Changes to the standard new case (AED 250,000, 36 months, 8%) |
| `create_status` | Expected answer when the case must be refused, such as 422 |
| `upload` | Sample file names, or `{"text": "AED\nRevenue 100"}` for a small made-up PDF |
| `ratios`, `figures` | Expected amounts by name. `null` means there must be no value |
| `needs_review` | Exactly the ratios that must be flagged |
| `warnings` | How many warnings there must be |

For a story, add a function whose name starts with `story_` to `end_to_end.py`.

Rules: work out the expected value by hand and never copy it from the app's output. Write the case before the feature. Never change an eval to make a feature pass.
