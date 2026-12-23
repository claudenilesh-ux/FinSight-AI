# Evals

Evals check the finished app from the outside, through the real API, with answers worked out by hand. Unit tests ask "does this piece of code work?". Evals ask "does the analyst get the right result?".

```bash
.venv/bin/python evals/run.py               # all suites
.venv/bin/python evals/run.py edge_cases    # one suite
.venv/bin/python evals/run.py serve         # API on port 8100 and a worker, for browser checks
.venv/bin/python evals/run.py retrieval --embedding ollama   # search with the real embedding model
.venv/bin/python evals/run.py ask --provider ollama          # answers with the real model (Mac)
.venv/bin/python evals/run.py agent --provider ollama        # the memo agent with the real model (Mac)
.venv/bin/python evals/run.py multi_agent --provider ollama  # the multi-agent review with the real model (Mac)
.venv/bin/python evals/run.py --gate        # all suites, then the gate against evals/baseline.json
.venv/bin/python evals/prove_gate.py        # proof that the gate blocks a worse prompt
```

Every run is recorded in the app database (see "Eval history and the gate" below). Add `--no-record` when you only want to see the scores.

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
| Agent | Does the memo agent stop with one right reason, use only engine numbers and cite every claim, inside its own case? | `agent.py` |
| Multi-agent | Does the team of agents run the analysts in parallel, catch a planted number in the critic, stop with one right reason and stay inside its case? | `multi_agent.py` |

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

## Agent suite (spec 07)

The agent runs in the worker, so the worker's mock mode decides what the "model" answers. One API stays up for the whole suite (output in `finsight-eval-workers/agent-api.log`):

1. A worker in `normal` mode indexes four cases: A (Dubai Star statement and notes), B (Al Noor's four files and, on purpose, the Dubai Star notes of another company), C (no documents) and E (the Dubai Star statement and the management letter with planted instructions). It runs A's memo (worked out word for word in the spec), the memo actions (edit, stale version, approve, final), C (`no_ratio_value`, no model call), E and B (isolation).
2. That worker stops, so the start rules can leave a run `queued` and see the 409.
3. One worker per other mock mode, one at a time (`repeat_tool`, `bad_tool_args`, `invent_number`, `uncited_claim`, `decision`, `over_budget`, `slow` with `LLM_TIMEOUT_SECONDS=1` and `LLM_DEADLINE_SECONDS=2`, `broken_json`, `obey_injection`), each with its log in `finsight-eval-workers/agent-worker-<mode>.log`. The first takes the queued run.
4. Isolation through the API (B's run and E's memo under case A answer 404), the log lines of every run, and the scores.

The suite works out its own scores (pass marks of the mock in brackets): numbers in memo claims that match an engine value (1.0), claims with 1 to 3 valid citations (1.0), runs that end with a reason within their step, token and time limits (1.0), stop reasons as worked out (1.0) and leaked citations in case B (0). A row whose setup check fails (E's search must list the letter's page 1; B's run must search, read a page and draft two sections) counts as **not run** and fails. Every worker gets `AGENT_TIMEOUT_SECONDS=300` and `LLM_DEADLINE_SECONDS=60`, so `.env` cannot change the worked limits. With `--provider ollama` only A and E run, against the real model (spec 07, R26).

## Multi-agent suite (spec 08a)

The review runs in the worker, so the worker's mock mode decides what each agent's "model" answers. One API stays up for the whole suite (output in `finsight-eval-workers/multi-agent-api.log`):

1. A worker in `normal` mode indexes cases A, B, C and E (as in the agent suite). It runs A's review (14 steps, six agents, the memo rendered exactly as spec 07's worked memo, the three analysts overlapping in time), spec 07's single agent on A for the comparison table, C (`no_ratio_value`, no model call, no agent rows), E (the planted letter, completed without its text) and B (isolation: `finished_incomplete`, no writer, 0 leaked citations).
2. That worker stops, so the API rules can leave a review `queued`: 422 for a body, 404 for an unknown case, 409 for a second review and for a single run, and 404 for B's run under A's case.
3. One worker per new mock mode, one at a time, each with its log in `finsight-eval-workers/multi-agent-worker-<mode>.log`: `plant_number` (takes the queued run; the critic sends the planted "4.75" back, round 2 passes, the memo equals the normal one), `stubborn_writer` (three refused drafts, `critic_rounds`), `wrong_tool` (the balance sheet analyst asks for a tool it may not use: `agent_stopped`) and `obey_injection` on E (`critic_rounds`, no memo).
4. The log lines of every review (`agent run:` with `kind=review`, one `review agent:` line per execution, `model call:` lines with the five prompts; no document text, query, "4.75" or `smith.langchain.com`) and the scores.

The suite works out its own scores (pass marks of the mock in brackets): numbers in memo claims that match an engine value (1.0), claims with 1 to 3 valid citations (1.0), reviews within their limits (at most 32 steps, 69,000 tokens plus five times the largest step, 390 s) (1.0), stop reasons as worked out (1.0), leaked citations in case B (0), the analysts overlap in A's run (latest start before the earliest end) and the critic catches the planted number. It also prints the single agent vs multi-agent table: rejections, model calls (`model call:` lines with the run's trace id), tokens, seconds and the parallel speed-up (recorded only). A row whose setup check fails (E's risk analyst must find the letter's page 1; B's risk analyst must search and read a page and an analyst must complete; the `plant_number` findings must hold "4.75") counts as **not run** and fails. With `--provider ollama` only A and E run, single and review, against the real model (spec 08a, R25).

## Resume after a crash (spec 08b)

The multi-agent suite gains one row, run last with its own worker in the mock mode `slow_cash_flow` (the cash flow analyst waits 3 s before each answer) and `LLM_DEADLINE_SECONDS=10`, so the review's lease is 100 s:

1. The row starts a review of A. **Setup check** (within 30 s, else **not run**): the balance sheet and profit and loss analysts are `completed` with 3 steps each and the cash flow analyst's execution 1 is `running` with k ≥ 1 steps. The row reads the run's lease token from `finsight_eval` at that moment.
2. It kills the worker with SIGKILL (return code −9) and starts a second worker (`normal`, `LLM_DEADLINE_SECONDS=10`, log `finsight-eval-workers/multi-agent-worker-normal-second.log`).
3. Within **240 s** of the kill (100 s lease + 60 s sweep + the resumed work): `completed`, `resumes` 1; the two finished analysts have one execution each, unchanged since the kill; the cash flow analyst has execution 1 `stopped` / `interrupted` with k steps and execution 2 `completed` with 3; `steps_used` 14 + k; the memo equals A's normal memo; numbers and citations 1.0.
4. The logs of both workers, read together: one `review claimed:` and one `review resumed: … resume=1` line, no model call of the two finished analysts after the kill, three of the cash flow analyst, one `agent run:` line ending `kind=review stopped_agent=None resumes=1` (none in the killed worker's log), arq's line with the job id `review-run:<id>:claim-1`, and no lease token the run held; no checkpoint row of the run's thread is left.

The other rows are extended: A's normal review has `resumes` 0 and its `agent run:` line ends ` resumes=0`; A's and B's reviews leave no checkpoint row; every `agent run:` line ends ` resumes=<n>` (only a `queue_unavailable` line, written by the API, has none); "within limits" allows 32 + `resumes` steps, and a resumed run's time is checked by its own row; no line of any worker or of the API holds `postgresql://` or any lease token of the suite's runs.

The jobs suite's killed-worker story waits up to 360 s (was 270 s): the review's arq timeout with its checkpoint saves makes the worker lock 310 s at the story's settings.

## Eval history and the gate (spec 09a)

**Metrics.** Every suite reports `rows_passed` (share of rows that passed, pass mark 1.0) and `rows_total` (number of rows), plus its named scores: explanations `explanations_ok` and `explanations_withheld`; retrieval Precision@5, Recall@5 and MRR@5 of the three modes and `leaked_results`; ask `routing_accuracy`, `citation_accuracy`, `citation_validity`, `faithfulness`, `no_answer_abstained`, `key_fact_hits`, `wrong_abstentions` and `leaked_citations`; agent and multi-agent `numbers_match_engine`, `claims_cited`, `runs_within_limits`, `stop_reasons` and `leaked_citations`, and multi-agent `analysts_overlap` and `planted_number_caught`. A full run has 50 metrics. A suite records its scores before its asserts (`evals/metrics.py`), so a failing row still reports them; a score whose row did not run is left out, so the gate reports it missing.

**End of a run.** `run.py` writes a results file (`--results PATH`, default `finsight-eval-workers/eval-results.json` in the temporary folder), runs the gate on it when `--gate` is given, records the run in the app database (one `eval_runs` row with the gate's result and one `eval_scores` row per metric), then prints the gate's report and its verdict. Before the first suite it checks that the app database is at the newest migration, so a long run is never lost; `--no-record` skips the check and the record. A suite that stops with an error outside its rows is recorded with 0 rows and the next suite still runs. Exit codes: 2 when the gate cannot compare, else 1 when a row, the gate or the record failed, else 0.

The record goes to `DATABASE_URL`. Agents never record into `.env`'s `finsight` database: they use the scratch database `finsight_evalcheck` (see `.claude/agents/worker.md`, "Eval runs and the app database").

**The gate** (`evals/gate.py`, no database) compares a results file with `evals/baseline.json`. A metric fails when it is missing from the run, below its pass mark (above, for a lower-is-better count), worse than the baseline at all, or when its pass mark got weaker or its direction changed. A new metric and a better one are reported, not failures. Prompt version changes are printed (`prompt changed: explain_ratio v1 -> v900`); only the scores decide. A run with named suites is compared on those suites only. Only mock runs are gated: an Ollama run is recorded, but `--gate` with `--provider ollama` or `--embedding ollama` is refused.

```bash
.venv/bin/python evals/gate.py RESULTS                       # the gate on a results file
.venv/bin/python evals/gate.py --update-baseline RESULTS     # write evals/baseline.json
.venv/bin/python evals/gate.py --check-baseline-change OLD NEW
```

**Margins.** The mock language model and the mock embedding are deterministic, so the same code gives the same scores: no drop is allowed (values are rounded to 4 decimals and compared after rounding). Margins for Ollama runs need repeated runs on a Mac and come with spec 09b.

**Raising the baseline.** When a score gets better on purpose, the gate prints `better ...` and passes. Run `gate.py --update-baseline RESULTS` with the results file of a clean full mock run (every row passed, default prompts) and commit `evals/baseline.json`, so the reviewer sees the new values in the diff. A new metric is added the same way.

**Lowering the baseline on purpose.** Start from `main`'s file, so the drop is measured against `main`'s values: `git checkout origin/main -- evals/baseline.json`, then `gate.py --update-baseline RESULTS --allow-drop`. The file's `accepted_drops` then names each lowered value, weaker pass mark or removed metric with its old and new value. CI's baseline step (`--check-baseline-change`) fails a pull request that lowers `baseline.json` against `main` without such an entry, and the reviewer checks every entry.

**The proof.** `evals/prove_gate.py` copies the prompts and `evals/worse_prompts/explain_ratio.v900.md` (v1 without its rule "do not invent a number") into a temporary folder, runs the explanations suite with `--prompts-folder` pointing there (the mock invents a number when the prompt lacks the rule), then runs the gate on that run. It passes only when the gate exits 1 with `explanations/rows_passed` 1.0 → 0.5714, `explanations_ok` 1.0 → 0.0 and `explanations_withheld` 0 → 7. CI runs it on every pull request.
