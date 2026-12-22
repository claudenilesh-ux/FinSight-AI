# 09a: Eval history and a CI gate that blocks a worse prompt

- **Status:** Approved (2026-12-22): spec check 2 passed after these fixes
- **Roadmap item:** Phase 9, "Eval runner stored in `eval_runs`; GitHub Actions gate fails when scores drop" and "Done when: CI blocks a deliberately worse prompt". The LLM judge, its rubric, the gold set and judge-vs-human agreement are spec 09b.
- **Branch:** `feat/09a-eval-history-gate`
- **Builds on:** `evals/run.py` and its nine suites as merged in PR 13 (spec 08b).
- **Size:** M (three tasks). Not an AI feature: no model call, no app prompt and no route is added; the mock gains one rule that reacts to a prompt (R13). The **migration is a risky part** (`docs/workflow.md`, "The faster process", point 6): findings about it keep the full round budget. Path: one spec check, one verifier round that also runs the evals and the proof, no separate judge, one GitHub review.

## Goal

Every eval run leaves a record (which scores, with which prompts, models and commit), and CI fails a pull request whose scores fall, naming the metric, its old value and its new value. Today `run.py` prints "26 of 26" and forgets it; a prompt change that makes answers worse only shows if a row's assert happens to catch it.

## User steps

1. Nilesh (or CI) runs `.venv/bin/python evals/run.py --gate`. After the suites, the run writes its results file, runs the gate on it (no database), records one `eval_runs` row with the gate's result and one `eval_scores` row per metric, then prints the gate's report and verdict, for example `Gate: PASS (50 metrics compared)`, and exits. Agents never do this against `.env`'s database (R20).
2. A pull request changes `explain_ratio` into a shorter prompt that drops the rule "do not invent" a number. CI's eval step prints `FAIL  explanations/explanations_ok: 1.0000 -> 0.0000 (allowed: >= 1.0000)` and the check turns red.
3. A pull request improves a score on purpose. The gate prints `better  retrieval/hybrid_mrr_at_5: 0.7810 -> 0.8000` and passes; the author runs `evals/gate.py --update-baseline <results file>` and commits `evals/baseline.json`, so the diff shows the new value to the reviewer.
4. A pull request lowers a value in `evals/baseline.json` without listing it in `accepted_drops`. CI's baseline step compares the file with `main`'s and fails, naming the metric (R19).

## Decisions (with reasons)

| Decision | Choice | Why |
|---|---|---|
| Where the history lives | Two tables, `eval_runs` and `eval_scores`, in the **app database** (`DATABASE_URL`, the one `alembic upgrade head` manages), written once at the end of a run in one transaction. **Not** in `finsight_eval`. | `finsight_eval` is dropped and rebuilt at the start of every suite (`prepare_database`), so a history there would be deleted by the next run. The app database keeps it, and the planned eval page (architecture §2.8) will read it from there with the normal API connection. |
| What CI compares against | A committed file, **`evals/baseline.json`**, not the database. | CI starts with an empty database on every run, so there is no history to compare with. A file in git is versioned with the code: a change to a baseline value is a line in the pull request's diff that the reviewer sees. The table is the history (trends, a later page); the file is the contract. |
| What is measured | Each suite reports **metrics**: `rows_passed` (share of rows that passed, pass mark 1.0) and `rows_total` (number of rows) for every suite, plus the named scores the suites already print today (table in "Metrics"). Each metric has a value, a short detail ("13 of 17"), a pass mark or none, and a direction (higher or lower is better). | The rows already decide pass or fail; the named scores say *how well*. `rows_total` catches a removed row ("never weaken an eval"). The direction matters for counts such as leaked citations, where up is worse. |
| Margins | **Mock (CI): no drop allowed.** A higher-is-better metric fails when `value < baseline`; a lower-is-better one when `value > baseline`. Values are rounded to 4 decimals when recorded, and compared after rounding. | The mock provider and the mock embedding are deterministic: the same code gives the same score on every run (the retrieval scores were measured three times in a row, identical; spec 05, V7). Any change is a real change. A margin for Ollama (for example 0.05 on shares) needs repeated Mac runs to set and is spec 09b's (known gap). |
| Pass marks | Taken from the run (the suites' code). A pass mark that is **weaker** than the baseline's (lower for higher-is-better, higher for lower-is-better), or a changed direction, is a gate failure. | A pass mark lowered in code to make a red row green is visible as a failure, not only in a diff. |
| The worse prompt | A test-only prompt file `evals/worse_prompts/explain_ratio.v900.md` (first line exactly `# explain_ratio v900`; v1 without its rule 1), loaded through a new setting **`LLM_PROMPTS_FOLDER`** that points the gateway at a temporary copy of `backend/ai/prompts/` plus that file. The **mock reads the prompt**: for an `explain_ratio` prompt whose instructions (the text before the data) do not contain the rule sentence, it invents a number, as a real model without that rule might. The setting stays (decided 2026-12-22) but is hardened (R12): absolute path only, a WARNING at API and worker start, and every run records whether the default folder was used. | The proof must change only the prompt, as a real regression would. A mock that ignored the prompt could never show that a prompt got worse. The worse file lives outside `backend/ai/prompts/`, so the app can never load it by accident; version 900 stays the highest in the proof's folder even after real v2, v3… files are added. |
| Where the gate lives | `evals/gate.py`: pure functions plus a small command line, no database and no network. `run.py --gate` calls the same function **before** recording, so the recorded row carries the gate's result. | The gate can be unit-tested in milliseconds with made-up results, and CI can run it on a results file. |
| Order at the end of a run | Write the results file → run the gate (pure, no database) → record once, with the gate's result → print the report and verdict → exit. | One write per run, and the record always says what the gate decided; a gate that ran after recording would need a second write or leave `gate_result` empty. |
| Which database agents record into | Never `.env`'s `DATABASE_URL` (Nilesh's `finsight` dev database, which agents must not migrate or write). Agents use a scratch app database `finsight_evalcheck` they create and migrate themselves, given on the command line (R20), or `--no-record`. CI has its own database. | `load_dotenv` does not override a value already in the environment, so `DATABASE_URL=…/finsight_evalcheck` on the command line wins over `.env`. |
| Recording is required | `run.py` checks **before the first suite** that the app database is at the Alembic head; if not, it stops with "The app database is not at the newest migration. Run `alembic upgrade head` in backend/ first, or add --no-record." A failed write at the end prints `NOT RECORDED: <error type>` and makes the run exit 1. Ollama runs are recorded too (provider `ollama`, `gate_result` null); only the gate refuses them. An Ollama record holds only the metrics the suites record in any mode: `rows_passed` and `rows_total` for every suite, plus any named score whose row ran (a NOT RUN score is not recorded, R2); the Ollama-only printed scores are not added (Metrics). | "Never checked" and "checked, nothing found" are different results (mistakes.md): a run that silently recorded nothing would look like a clean history. Checking first means a 10-minute run is never lost to a missing migration. |
| Existing commands | `run.py`, `run.py <suites>`, `run.py serve`, `--provider` and `--embedding` keep their arguments, output and exit codes; the new options are all optional. The only new behaviour of an old command is recording, which needs the app database at head (or `--no-record`). | Nobody's habits or CI lines break; the one change is stated where it stops a run. |

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `evals/metrics.py` defines `Metric` and the helpers in "Shared contract". `share(part, whole)` gives `round(part / whole, 4)` and detail `"<part> of <whole>"`; a whole of 0 gives value **0.0** and detail `"0 of 0"` (an empty score proves nothing). A part greater than the whole, a non-finite value, a negative count, or a suite or metric id not matching `^[a-z0-9_]+$` raises `ValueError`. Recording the same suite and metric twice raises `ValueError`. | `evals/tests/test_metrics.py`, one test per rule |
| R2 | Every suite records its metrics (table "Metrics") **before** its asserts, so a failing row still reports its score. A score whose row did not run (`None` today, "NOT RUN") is **not recorded**, so the gate reports it missing. `run.py` adds `rows_passed` and `rows_total` for every suite that was chosen. | `evals/tests/test_metrics.py` (a NOT RUN score is absent); the verifier's full run lists every metric of the table |
| R3 | A suite that raises an `Exception` outside its rows (for example its API does not start) is printed with its error type, recorded with `rows_passed` 0.0 ("0 of 0") and `rows_total` 0, and the next suite still runs; the run's `passed` (results file and `eval_runs.passed`) is **false** and the run exits 1. A `SystemExit` from `prepare_database` (such as "finsight_eval is in use") is not a suite error: it stops the whole run at once, with no results file, no gate and no record, and exit 1. | `evals/tests/test_run_results.py` with a suite function that raises (`passed` false) and one whose `prepare_database` raises `SystemExit` (`record_eval_run` never called, exit 1) |
| R4 | After the suites, `run.py` writes the **results file** (format in "Shared contract") to `--results PATH`, default `$TMPDIR/finsight-eval-workers/eval-results.json`, **before** recording and before the gate, also when rows failed. It holds no database address, no environment value other than the ones named in the format, and no document text. | `test_run_results.py`: the file's keys are exactly the contract's; no `postgresql://` in it |
| R5 | `prompt_versions` holds, for every prompt name in the prompts folder in effect, the highest version (the one the gateway loads; no caller passes a version today). `run.py` computes it explicitly as `all_prompt_versions(<folder in effect>)`: the absolute `--prompts-folder` path when given, else the default `backend/ai/prompts/` folder; never from `run.py`'s own environment, which may hold a `.env` value. `git_commit` is `git rev-parse HEAD` (40 hex characters) or `null` when git fails; `git_dirty` is whether `git status --porcelain` printed anything, or `null`. | `test_run_results.py`; `backend/tests/test_ai_prompts.py` for `all_prompt_versions` |
| R6 | `run.py` records the run in the app database: one `eval_runs` row and one `eval_scores` row per metric, in one transaction, through `database/eval_history.py`'s `record_eval_run`, **once**, after the gate (order in Decisions). `eval_scores.passed` is null without a pass mark, `value >= pass_mark` for higher-is-better and `value <= pass_mark` for lower-is-better. Mock and Ollama runs are both recorded. The check in Decisions ("Recording is required") runs before the first suite. `--no-record` skips both the check and the write and prints `Not recorded (--no-record).` A failed write prints only `NOT RECORDED: <error type>` (never the address or the message, which can hold the address) and the run exits 1. `serve` never records. | `backend/tests/test_eval_history.py` (rows written, values, `passed` for both directions and on the mark, rollback on a bad metric); `test_run_results.py` for the messages and the call order. `test_run_results.py` never reaches a database: it monkeypatches `is_at_head` and `record_eval_run` |
| R7 | Migration `add_eval_runs` (down revision `5dc6068c63f2`) creates the two tables exactly as in "Shared contract", with every check constraint; downgrade drops both. `alembic check` is clean against `finsight_test`. `conftest.py` empties both tables before each test. | `backend/tests/test_migration_eval_runs.py`: upgrade, downgrade, upgrade; one test per check constraint (a row that breaks only that check is refused); `alembic check` |
| R8 | **The gate** (`evals/gate.py`, `compare(run, baseline) -> GateReport`) applies, per metric of the baseline in a compared suite: (a) missing from the run → **fail** `missing from this run`; (b) below its pass mark (or above it, for lower-is-better) → **fail**; (c) worse than the baseline at all (mock: margin 0) → **fail**; (d) pass mark weaker than the baseline's (a pass mark that goes from a number to null counts as weakened), or direction changed → **fail**. A metric in the run but not the baseline → **new**, reported, not a failure. Better than the baseline → **better**, reported, not a failure. Compared suites: all baseline suites for a full run (a baseline suite the run lacks fails as missing); only the run's own suites for a run with named suites, and the report lists the others as `not compared`. | `evals/tests/test_gate.py` (cases G1–G16 in "Evals") |
| R9 | The gate's output has exactly the line forms in "Shared contract", lists only failures, new and better metrics (plus a count of unchanged ones) and every changed prompt version, and ends `Gate: PASS (<n> metrics compared)` or `Gate: FAIL (<n> problems)`. Exit codes: **0** pass, **1** a score problem, **2** not comparable or unreadable (no or invalid baseline or results file, unknown keys, a non-finite value, a duplicate metric, a different provider or embedding model, a baseline with no metrics). | `test_gate.py` |
| R10 | `evals/gate.py --update-baseline RESULTS` writes `evals/baseline.json` (sorted keys, 2-space indent, metrics sorted by suite then metric, ending with a new line). It refuses (exit 2, nothing written) a run that is not a full run, not `provider` `mock`, not embedding `mock-hash-v1` (*changed after the PR review, 2026-12-22*), was made with a non-default prompts folder (`prompts_folder_default` false), or has any failed row; and a run that would lower any metric, weaken a pass mark, drop a metric or change a metric's direction, unless `--allow-drop` is given; then the baseline's `accepted_drops` lists each such change (`{"suite", "metric", "kind", "from", "to"}`, `kind` one of `value`, `pass_mark`, `removed`, `direction`; `to` null for `removed` and for a pass mark that went from a number to null, kind `pass_mark`; for `direction`, `from` and `to` are the old and new `higher_is_better`, `true` or `false`, and the metric's value and pass mark are not compared, *changed after the build verifier, 2026-12-22*), so the diff names it. Without `--allow-drop`, `accepted_drops` is `[]`. A **missing** baseline file is allowed only here (the first baseline is written, every metric `new`); a baseline file that exists but is invalid still exits 2, unchanged. | `test_gate.py` (G17–G22, G30) |
| R11 | `run.py --gate [--baseline PATH]` ends in this order: write the results file → run the gate on it (pure, no database; also when rows failed, so the report shows the scores) → record once with `eval_runs.gate_result` (`pass`, `fail`, `error`; null without `--gate`) → print the report and the verdict (`NOT RECORDED: …` before it when the write failed) → exit. Exit 2 for a gate error; else 1 if rows failed, the gate failed or the record failed; else 0. `--gate` with `--provider ollama` or `--embedding ollama` is refused at the start (exit 2: "The gate compares mock runs only."). | `test_run_results.py` (call order checked with the monkeypatched gate and `record_eval_run`) |
| R12 | `LLM_PROMPTS_FOLDER`: when set and not empty, `ai.prompts` loads prompt files from that folder instead of `backend/ai/prompts/`; empty or unset means the default (an empty value is missing, mistakes.md). A value that is not an **absolute** path to an existing folder stops the API and the worker at start with `LLM_PROMPTS_FOLDER must be an absolute path to an existing folder.` When it is set and not empty, the API and the worker log one **WARNING** at start: `Prompts are loaded from <folder>, not the default folder.` (once, at start only, not on each model call). The folder is read at each load (so `monkeypatch` of `PROMPTS_FOLDER` in the existing tests still works). Because `backend/ai/settings.py` calls `load_dotenv()`, which refills a **missing** variable from `.env` (but never one already set, even to ""), `run.py` **sets** `LLM_PROMPTS_FOLDER=""` in the environment of every API and worker it starts (eval suites and `serve`), or to the absolute path of `--prompts-folder PATH` when given; it never just removes it. The results file and `eval_runs` record `prompts_folder_default` (true when the default folder was used). `.env.example` documents it as "for the eval gate's proof only; absolute path". | `test_ai_prompts.py` (empty = default, relative path refused, folder read at each load), `test_ai_providers.py` (start refused; WARNING at start, none when empty), `test_run_results.py`: starts a **real backend process** with the environment `run.py` builds while `os.environ` holds `LLM_PROMPTS_FOLDER=<a tmp folder with a fake explain_ratio.v7.md>` (as a `.env` value loaded by `run.py` would), and the child also calls `load_dotenv` on a tmp `.env` file with the same line before importing `ai.prompts`; the child prints `prompts_folder()` and `all_prompt_versions()["explain_ratio"]`, which must be the default folder and 1; with `--prompts-folder` it must be that folder |
| R13 | The mock, for a prompt whose first line starts with `# explain_ratio v` and whose instructions, the text **before** the data block (before the last `<data>\n`, the same split the mock already uses to read the data), do **not** contain the exact sentence `NUMBER_RULE` = "Do not calculate, round, add up or estimate any number, and do not invent one.", adds the same invented sentence as `invent_number` mode (once, also in `invent_number` mode), in every mode that answers (modes that return no answer, such as `broken_json` or `unavailable`, are unchanged). `explain_ratio.v1.md` contains `NUMBER_RULE` (a test fails if its wording drifts). Every other prompt and every existing mock answer is unchanged. | `test_ai_providers.py`: v1 → no invented number; v1 without the sentence → "9999"-style invented number; v1 without the sentence but with `NUMBER_RULE` inside the data (a company name) → still invented; invent mode → one invented sentence; agent, answer and review prompts unchanged (existing tests) |
| R14 | The explanations suite gains one row, `normal_score_explanations`, last of the `normal_` rows: it explains the six Dubai Star ratios and Al Noor's current ratio (7 requests), records `explanations_ok` = share of `ok` and `explanations_withheld` = count of `withheld`, then asserts 7 of 7 ok. | Eval: 7 of 7, 0 withheld (mock, normal prompts) |
| R15 | **The proof**, `evals/prove_gate.py`: copies `backend/ai/prompts/*.md` and `evals/worse_prompts/explain_ratio.v900.md` into a temporary folder (an absolute path); runs `run.py explanations --prompts-folder <it> --no-record --results <tmp file>` (no `--gate`: that run exits 1 because rows fail, which proves nothing about the gate); then runs `gate.py <tmp file>` on its own; and passes only if (setup check, else **NOT RUN** and exit 1) the results file exists and says `prompt_versions.explain_ratio` = 900 and `prompts_folder_default` false, and `gate.py` exited **1** (not 0, not 2) with output that contains `prompt changed: explain_ratio v1 -> v900` and the three FAIL lines worked out in "Evals" (P1). It prints `Proof: PASS (the gate blocked the worse prompt)`. | CI step; verifier runs it |
| R16 | CI (`checks.yml`, job "API tests and evals"): after the API tests, `python -m alembic upgrade head` (backend) on **CI's own** app database (the service container; never a developer database); `python -m pytest evals/tests`; the baseline-change check of R19: the repository is private and the first checkout has `persist-credentials: false`, so a later `git fetch origin main` has no credentials and fails; instead a **second `actions/checkout`** step reads `main` (`ref: main`, `path: main-tree`, `sparse-checkout: evals/baseline.json`, `sparse-checkout-cone-mode: false`, `persist-credentials: false`); the next step (bash, `-e -o pipefail`) runs `listed=$(git -C main-tree ls-tree --name-only HEAD -- evals/baseline.json)` and writes an empty `$RUNNER_TEMP/main-baseline.json` only when `$listed` is empty (the file is really absent on `main`), else copies `main-tree/evals/baseline.json` there; any git or checkout error fails the step ("never checked" is not "checked, nothing found"); then `python evals/gate.py --check-baseline-change "$RUNNER_TEMP/main-baseline.json" evals/baseline.json`. Then `python evals/run.py --gate --results "$RUNNER_TEMP/eval-results.json"`, which **replaces** the existing `python evals/run.py` step (the suites run once); `python evals/prove_gate.py`; then the existing loop tests. `timeout-minutes` goes from 20 to **30** (*changed after the build verifier, 2026-12-22*: measured locally, API tests 437 s, evals 879 s, proof 49 s, about 23 minutes, too close to 25); the job's measured time is written in the tracker. Still no AI, no secrets, mock only. | Green checks on the pull request; times in the tracker |
| R17 | `evals/baseline.json` is created by `--update-baseline` from a clean full mock run on this branch, and its values equal the ones already recorded where the tracker has them (routing 41 of 41, citation accuracy 13 of 17, validity 17 of 17, faithfulness 17 of 17, wrong abstentions 0, no-answer 2 of 2, hybrid Recall@5 0.912 and MRR@5 0.781 to 3 decimals, key fact hits 5 of 17 = 0.2941, every rows count as printed by the same run). It is created from a run on the scratch database of R20, never on `.env`'s database. | Verifier compares the file with this list and the run's printout |
| R18 | README (`evals/README.md`: the gate, the margins, `--update-baseline`, the proof, and how to lower a baseline on purpose: start from `main`'s file with `git checkout origin/main -- evals/baseline.json`, then `--update-baseline --allow-drop`, so `accepted_drops` names `main`'s values), `docs/architecture.md` §2.8 (history in the app database, baseline file, gate rules) and the tracker are updated. No UI change and no API route. | Read by the verifier |
| R19 | **Baseline lowered against `main`.** `python evals/gate.py --check-baseline-change OLD NEW` (pure, no database) compares `main`'s baseline (OLD) with the pull request's (NEW). It fails (exit 1, one `FAIL  <id>: baseline <kind> lowered <from> -> <to> without an accepted_drops entry` line each) for every metric of OLD whose value got worse (by its direction), whose pass mark got weaker (including from a number to null: kind `pass_mark`, `to` null), that is missing from NEW, or whose `higher_is_better` changed (kind `direction`, `from`/`to` `true` or `false`; its line is `FAIL  <id>: baseline direction changed higher_is_better <from> -> <to> without an accepted_drops entry`, and its value and pass mark are not compared; *changed after the build verifier, 2026-12-22*), **unless** NEW's `accepted_drops` has an entry with the same `suite`, `metric`, `kind`, `from` and `to`. An OLD file that is empty (main has no baseline yet; CI writes an empty file only when `main-tree` shows the file is absent, R16) prints `No baseline on main yet; nothing to compare.` and exits 0. An invalid file exits 2. The orchestrator's GitHub review step also diffs the file: the `/code-review` request names `git diff origin/main -- evals/baseline.json` and asks the reviewer to check every value change and every `accepted_drops` entry; the pull request description shows the same diff. | `test_gate.py` (G23–G29, G31) |
| R20 | **Agents never record into `.env`'s database.** `.env`'s `DATABASE_URL` is Nilesh's `finsight` dev database; workers, the verifier and the judge never migrate it or write to it. For a recorded run they use a scratch app database **`finsight_evalcheck`** on the same server: (1) create it if missing, with AUTOCOMMIT `CREATE DATABASE finsight_evalcheck` while connected to the **`postgres` maintenance database** (never to `finsight`); (2) `alembic upgrade head` on it; (3) `run.py --gate …` with it. The URL is `.env`'s with only the database name changed, built **inside a subshell** so the password is never typed, echoed or printed: the one-liner is in "R20 procedure" below. Passing `DATABASE_URL` on the command line works because `load_dotenv` never overrides a value already in the environment. A plain eval run that needs no record uses `--no-record` instead. The URL holds a password: it is never printed in a report or log. CI uses its own database (R16). | Task 0 (the orchestrator) writes this procedure into `.claude/agents/verifier.md`, `.claude/agents/worker.md` and `.claude/agents/judge.md` (each runs `evals/run.py`); the verifier checks those files and that `finsight` has no `eval_runs` table after the work |
| R21 | The end-to-end run (Evals, last row) right after the baseline is written prints **no** `better` and **no** `new` line: a second full run gives exactly the baseline's values (determinism check). | Verifier runs it and pastes the gate report |

### R20 procedure

From the project folder. The subshell keeps `DATABASE_URL` out of the calling shell, and the URL is only ever held in a variable:

```bash
( export DATABASE_URL="$(.venv/bin/python -c 'import os; from dotenv import load_dotenv; from sqlalchemy.engine import make_url; load_dotenv(".env"); print(make_url(os.environ["DATABASE_URL"]).set(database="finsight_evalcheck").render_as_string(hide_password=False))')" && .venv/bin/python -c 'import os; from sqlalchemy import create_engine, text; from sqlalchemy.engine import make_url; e = create_engine(make_url(os.environ["DATABASE_URL"]).set(database="postgres"), isolation_level="AUTOCOMMIT"); c = e.connect(); found = c.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": "finsight_evalcheck"}).first(); found or c.execute(text("CREATE DATABASE finsight_evalcheck")); print("finsight_evalcheck ready")' && (cd backend && ../.venv/bin/python -m alembic upgrade head) && .venv/bin/python evals/run.py --gate )
```

Add `--results PATH` or named suites to the last command as needed. Never add `echo $DATABASE_URL`, `set -x` or `env` to it.

## Metrics (mock pass marks; values known today in brackets)

Every suite also has `rows_passed` (share, pass mark 1.0, higher) and `rows_total` (count, no pass mark, higher). Shares are `share(...)`; counts are `count(...)`. A full run has **50** metrics: 18 `rows_` metrics (9 suites × 2) plus the 32 below (explanations 2, retrieval 10, ask 8, agent 5, multi_agent 7).

| Suite | Metric id | Kind, direction | Pass mark | Known value |
|---|---|---|---|---|
| explanations | `explanations_ok` | share, higher | 1.0 | 7 of 7 (R14) |
| explanations | `explanations_withheld` | count, lower | 0 | 0 |
| retrieval | `hybrid_recall_at_5`, `hybrid_mrr_at_5` | score, higher | 0.80, 0.65 | 0.912, 0.781 |
| retrieval | `hybrid_precision_at_5`, `vector_…` and `keyword_…` `precision/recall/mrr_at_5` (7 more) | score, higher | none | tracker (spec 05) |
| retrieval | `leaked_results` | count, lower | 0 | 0 |
| ask | `routing_accuracy`, `citation_validity`, `faithfulness`, `no_answer_abstained` | share, higher | 1.0 each | 41/41, 17/17, 17/17, 2/2 |
| ask | `citation_accuracy` | share, higher | 0.7059 (12 of 17) | 13 of 17 = 0.7647 |
| ask | `key_fact_hits` | share, higher | none | 5 of 17 = 0.2941 |
| ask | `wrong_abstentions` | count, lower | 1 | 0 |
| ask | `leaked_citations` | count, lower | 0 | 0 |
| agent, multi_agent | `numbers_match_engine`, `claims_cited`, `runs_within_limits`, `stop_reasons` | share, higher | 1.0 each | 1.0 each |
| agent, multi_agent | `leaked_citations` | count, lower | 0 | 0 |
| multi_agent | `analysts_overlap`, `planted_number_caught` | count of `True` (1 or 0), higher | 1 | 1 |

The single-vs-multi comparison lines and Ollama-only scores stay printed only (not metrics). The retrieval scores are recorded with `score(value, detail)` where detail is the value to 3 decimals.

## Edge cases

- **Baseline file missing:** exit 2 for a gate run; allowed only for `--update-baseline`, which writes the first baseline (G22). An existing but invalid baseline is exit 2 also for `--update-baseline`.
- **`LLM_PROMPTS_FOLDER` relative (`prompts`), or not a folder:** API and worker refuse to start (R12). `run.py --prompts-folder` turns a relative path into an absolute one before passing it on.
- **`.env` has `LLM_PROMPTS_FOLDER` set:** the eval servers still use the default folder, because `run.py` sets it to "" (R12).
- **`finsight_eval` in use (`prepare_database` raises `SystemExit`):** the whole run stops, nothing written or recorded, exit 1 (R3).
- **A suite errors:** run `passed` false, other suites still run (R3).
- **Results or baseline file not JSON, wrong `format`, unknown or missing key:** gate exit 2 with the file and the key named; nothing compared.
- **Value NaN, infinity, a string or a bool in a metric:** exit 2 (R9). `json.loads` accepts `NaN`; the gate checks with `math.isfinite`.
- **Duplicate metric** (same suite and metric twice) in either file: exit 2.
- **Baseline with zero metrics:** exit 2 ("an empty baseline proves nothing").
- **Different provider or embedding model** (an Ollama run against the mock baseline): exit 2, "not comparable". A different `llm_model` is printed as information only (the mock is always `mock`).
- **Prompt versions differ:** printed `prompt changed: <name> v<a> -> v<b>` (also `added`/`removed`); not a failure by itself, only the scores decide.
- **Exactly on the pass mark** (citation accuracy 12 of 17 = 0.7059): passes the pass mark; fails the gate only if the baseline is higher (it is 0.7647, so 12 of 17 fails as a drop). Rounding: both values rounded to 4 decimals before comparing.
- **A row removed:** `rows_total` falls → fail. **A row added:** `rows_total` rises → better.
- **A new suite or metric:** new, passes; it is gated after the next `--update-baseline`.
- **Named suites (`run.py ask --gate`):** only `ask` compared; others listed as `not compared`. `--update-baseline` refuses such a run.
- **Two runs at once:** unchanged rule (one eval run at a time); two records would simply be two rows.
- **App database behind head, or unreachable:** stopped before the first suite (R6), unless `--no-record`.
- **`git` missing or not a repository:** `git_commit` and `git_dirty` are `null`; recorded and printed as `unknown`.
- **`LLM_PROMPTS_FOLDER` without some prompt files:** that prompt's load fails as today (`PromptError` → the feature's usual "unavailable"); the proof copies every file, so only `explain_ratio` changes.
- **Baseline lowered in the same pull request:** the gate itself passes (it compares with the PR's own file), but the baseline-change check (R19) fails unless `accepted_drops` names each lowered metric with `main`'s value and the new one; then the reviewer sees and judges it (known gap).
- **No baseline on `main` yet (this pull request):** the `main-tree` checkout succeeds and `git ls-tree` lists nothing, so CI writes an empty OLD file; the baseline-change check prints `No baseline on main yet; nothing to compare.` and passes.
- **Reading `main` fails in CI** (checkout error, git error in `main-tree`): the step fails; an empty OLD is written only when the file is shown to be absent, never as a fallback for an error (R16).

## Shared contract

**`evals/metrics.py`**

```python
@dataclass(frozen=True)
class Metric:
    suite: str            # ^[a-z0-9_]+$, a suite name of run.py
    metric: str           # ^[a-z0-9_]+$
    value: float          # finite, rounded to 4 decimals
    detail: str           # at most 100 characters, such as "13 of 17"
    pass_mark: float | None
    higher_is_better: bool

def share(suite, metric, part: int, whole: int, pass_mark: float | None = None) -> Metric
def count(suite, metric, number: int, pass_mark: float | None = None, higher_is_better: bool = False) -> Metric
def score(suite, metric, value: float, detail: str, pass_mark: float | None = None) -> Metric  # higher is better
def record(metric: Metric) -> None      # module-level list; ValueError on a duplicate
def recorded() -> list[Metric]
def clear() -> None                     # run.py calls it once at the start of a run
```

**Results file** (`format` 1; JSON, keys exactly these):

```json
{"format": 1, "started_at": "2026-12-22T10:00:00+00:00", "finished_at": "…", "duration_seconds": 612.4,
 "git_commit": "<40 hex> or null", "git_dirty": false, "provider": "mock", "llm_model": "mock",
 "embedding_model": "mock-hash-v1", "prompt_versions": {"agent_step": 2, "explain_ratio": 1, "…": 1},
 "prompts_folder_default": true, "suites": ["correctness", "…"], "full_run": true,
 "suite_seconds": {"correctness": 12.3}, "rows_passed": 120, "rows_total": 120, "passed": true,
 "metrics": [{"suite": "ask", "metric": "citation_accuracy", "value": 0.7647, "detail": "13 of 17",
              "pass_mark": 0.7059, "higher_is_better": true}]}
```

**`evals/baseline.json`** (`format` 1): `format`, `git_commit`, `provider`, `llm_model`, `embedding_model`, `prompt_versions`, `metrics` (same item shape), `accepted_drops` (list of `{"suite", "metric", "kind", "from", "to"}`; `kind` is `value`, `pass_mark`, `removed` or `direction`; `to` is null for `removed`; for `direction`, `from` and `to` are `true` or `false` (the old and new `higher_is_better`) and a number or null there is refused, exit 2; *`direction` changed after the build verifier, 2026-12-22*).

**`evals/gate.py`**: `compare(run: dict, baseline: dict) -> GateReport` (fields `problems: list[str]`, `new: list[str]`, `better: list[str]`, `prompt_changes: list[str]`, `not_compared: list[str]`, `unchanged: int`, `passed: bool`); `read_json(path, kind) -> dict` raises `GateError` (exit 2); `main(arguments) -> int`. Command line: `python evals/gate.py RESULTS [--baseline PATH]` , `python evals/gate.py --update-baseline RESULTS [--allow-drop] [--baseline PATH]` and `python evals/gate.py --check-baseline-change OLD NEW` (R19; function `check_baseline_change(old: dict | None, new: dict) -> list[str]`, the problem lines); default baseline `evals/baseline.json`.

Output lines (values with 4 decimals; `<id>` is `suite/metric`):

```
Eval gate: run <commit 7 or unknown> vs baseline <commit 7 or unknown> (provider mock, embedding mock-hash-v1)
  prompt changed: explain_ratio v1 -> v900
  FAIL  <id>: <old> -> <new> (allowed: >= <old>)          # drop; "<= <old>" for lower-is-better
  FAIL  <id>: <new> is below its pass mark <mark>         # "above" for lower-is-better
  FAIL  <id>: missing from this run
  FAIL  <id>: pass mark weakened <old mark> -> <new mark>
  FAIL  <id>: direction changed
  new   <id>: <new> (not gated yet; add it with --update-baseline)
  better <id>: <old> -> <new> (update the baseline with --update-baseline)
  not compared: <suite>, <suite> (this run did not include them)
Gate: PASS (<n> metrics compared) | Gate: FAIL (<n> problems)
```

Baseline-change check (R19): `FAIL  <id>: baseline <value|pass_mark|removed> lowered <from> -> <to or missing> without an accepted_drops entry` or `FAIL  <id>: baseline direction changed higher_is_better <true|false> -> <true|false> without an accepted_drops entry` (*changed after the build verifier, 2026-12-22*), then `Baseline change: PASS` or `Baseline change: FAIL (<n> problems)`; or `No baseline on main yet; nothing to compare.`

A metric that both drops and falls below its pass mark gets both FAIL lines.

**`run.py`** new options, all optional: `--gate`, `--baseline PATH`, `--results PATH`, `--no-record`, `--prompts-folder PATH` (an existing folder, made absolute, else exit 2). Existing commands keep their arguments, output and exit codes; the one new behaviour is recording (Decisions, "Existing commands"). One helper builds the environment of every API and worker `run.py` starts (suites and `serve`) and sets `LLM_PROMPTS_FOLDER` in it (R12).

**`backend/ai/prompts.py`**: `prompts_folder() -> Path`; `all_prompt_versions(folder: Path | None = None) -> dict[str, int]`. **`backend/ai/providers.py`**: `NUMBER_RULE` (constant). **`backend/ai/settings.py`**: the `LLM_PROMPTS_FOLDER` check (`SettingsError`, absolute existing folder) and `warn_if_prompts_folder_changed(logger)`, called once at start by `backend/main.py` and `backend/worker.py` (not from `read_settings`, which runs on every model call).

**`backend/database/eval_history.py`**: `record_eval_run(database_url: str, results: dict, gate_result: str | None) -> UUID` (its own engine with `NullPool`, one transaction, `connect_timeout=5`); `is_at_head(database_url: str) -> bool` (False only when the database is behind; a database that cannot be reached raises its error, and `run.py` prints `The app database could not be checked (<error type>). Start it, or add --no-record.`; *changed after the build verifier, 2026-12-22*).

**Tables** (migration `add_eval_runs`, down revision `5dc6068c63f2`):

`eval_runs`: `id` uuid PK; `started_at`, `finished_at` timestamptz not null, check `finished_at >= started_at`; `duration_seconds` Numeric(10,1) not null, check `>= 0`; `git_commit` String(40) null, check null or `~ '^[0-9a-f]{40}$'`; `git_dirty` Boolean null; `provider` String(20) not null, check in (`mock`, `ollama`); `llm_model`, `embedding_model` String(100) not null; `prompt_versions` JSONB not null; `suites` ARRAY(String(30)) not null, check `cardinality(suites) > 0`; `full_run` Boolean not null; `prompts_folder_default` Boolean not null; `suite_seconds` JSONB not null; `rows_passed`, `rows_total` Integer not null, check `0 <= rows_passed <= rows_total`; `passed` Boolean not null (every row passed and no suite errored); `gate_result` String(10) null, check null or in (`pass`, `fail`, `error`); `created_at` timestamptz not null default `now()`.

`eval_scores`: `id` uuid PK; `run_id` uuid not null FK `eval_runs.id` ON DELETE CASCADE, indexed; `suite` String(30) and `metric` String(60) not null, each check `~ '^[a-z0-9_]+$'`; `value` Numeric(12,4) not null; `pass_mark` Numeric(12,4) null; check `value` and `pass_mark` not in (`NaN`, `Infinity`, `-Infinity`); `detail` String(100) not null; `higher_is_better` Boolean not null; `passed` Boolean null, check `(pass_mark IS NULL) = (passed IS NULL)` (`value >= pass_mark` for higher-is-better, `value <= pass_mark` for lower-is-better, set by `record_eval_run`); unique (`run_id`, `suite`, `metric`).

## Out of scope

- The LLM judge, its rubric and prompt, the gold set, judge-vs-human agreement and bias tests (spec 09b).
- An eval page or a `GET /eval-runs` route (another thread owns the UI; the tables are ready for it).
- Gating Ollama runs (they are recorded). Running the gate against `main`'s baseline file instead of the pull request's own (R19 only checks that the file was not lowered without an `accepted_drops` entry).
- Cleaning old `eval_runs` rows.

## Evals

Expected values worked out by hand. The gate cases use a tiny made-up baseline **B**: `ask/citation_accuracy` 0.7647 (pass mark 0.7059, higher), `ask/leaked_citations` 0 (pass mark 0, lower), `ask/rows_total` 26 (no pass mark, higher), `retrieval/hybrid_mrr_at_5` 0.7810 (pass mark 0.65, higher); provider mock, embedding `mock-hash-v1`, prompts `{"explain_ratio": 1}`.

| Suite | Case | Expected result |
|---|---|---|
| Gate (`test_gate.py`) | G1 run equal to B, full run | exit 0; `Gate: PASS (4 metrics compared)` |
| | G2 citation accuracy 0.7059 (12 of 17) | exit 1; `FAIL  ask/citation_accuracy: 0.7647 -> 0.7059 (allowed: >= 0.7647)`; no pass-mark line (on the mark) |
| | G3 citation accuracy 0.6471 | exit 1; the drop line and `FAIL  ask/citation_accuracy: 0.6471 is below its pass mark 0.7059`; `Gate: FAIL (2 problems)` |
| | G4 leaked citations 1 | exit 1; `FAIL  ask/leaked_citations: 0.0000 -> 1.0000 (allowed: <= 0.0000)` and `… 1.0000 is above its pass mark 0.0000` |
| | G5 `hybrid_mrr_at_5` missing, full run | exit 1; `FAIL  retrieval/hybrid_mrr_at_5: missing from this run` |
| | G6 run has `ask/new_score` 0.5 too | exit 0; `new   ask/new_score: 0.5000 (not gated yet; …)` |
| | G7 MRR 0.8000 | exit 0; `better retrieval/hybrid_mrr_at_5: 0.7810 -> 0.8000 …` |
| | G8 rows total 25 | exit 1 (row removed) |
| | G9 run with only `ask` (named suites), no retrieval metrics | exit 0; `not compared: retrieval (…)` |
| | G10 citation accuracy pass mark 0.6 in the run | exit 1; `pass mark weakened 0.7059 -> 0.6000` |
| | G11 leaked citations with `higher_is_better` true | exit 1; `direction changed` |
| | G12 run provider `ollama` | exit 2 |
| | G13 a value `NaN` (from the JSON text `NaN`) | exit 2 |
| | G14 duplicate metric in the run | exit 2 |
| | G15 baseline file missing; baseline with no metrics; unknown key in a metric | exit 2 each |
| | G16 `explain_ratio` 2 in the run | `prompt changed: explain_ratio v1 -> v2`; result from the scores only (exit 0 when equal) |
| Baseline update | G17 full clean mock run | file written as R10; `accepted_drops` [] |
| | G18 run with a failed row; G19 named-suite run; G20 Ollama run | exit 2, file unchanged |
| | G21 run with a lower metric: without `--allow-drop` exit 2; with it, written and `accepted_drops` = `[{"suite": "ask", "metric": "citation_accuracy", "kind": "value", "from": 0.7647, "to": 0.7059}]` | as stated |
| | G22 `--update-baseline` with no baseline file: written (exit 0); with a baseline file that is not JSON: exit 2, file unchanged; plain gate with no baseline file: exit 2 | as stated |
| | G18b run with `prompts_folder_default` false | exit 2, file unchanged |
| Baseline change (R19) | G23 OLD = B, NEW = B | exit 0, `Baseline change: PASS` |
| | G24 NEW has `ask/citation_accuracy` 0.7059, no `accepted_drops` | exit 1; `FAIL  ask/citation_accuracy: baseline value lowered 0.7647 -> 0.7059 without an accepted_drops entry` |
| | G25 as G24 with a matching `accepted_drops` entry; and with an entry whose `from` is wrong | exit 0; exit 1 |
| | G26 NEW lacks `retrieval/hybrid_mrr_at_5`; NEW has leaked-citations pass mark 1 (weaker, lower-is-better); NEW has leaked citations 1 (worse, lower-is-better) | exit 1 each (`removed`, `pass_mark`, `value`) |
| | G27 OLD file empty (no baseline on main); OLD not JSON | exit 0 with `No baseline on main yet; nothing to compare.`; exit 2 |
| Direction change (*added after the build verifier, 2026-12-22*) | G28 NEW has `ask/leaked_citations` with `higher_is_better` true (pass mark 0), no entry; also with value 3; NEW has `ask/citation_accuracy` with `higher_is_better` false | exit 1 each; `FAIL  ask/leaked_citations: baseline direction changed higher_is_better false -> true without an accepted_drops entry` |
| | G29 as G28 with the entry `{"suite": "ask", "metric": "leaked_citations", "kind": "direction", "from": false, "to": true}`; with `from`/`to` swapped; with a `value` entry instead; the entry with no change | exit 0; exit 1; exit 1; exit 0 |
| | G30 `--update-baseline` with the flipped run: without `--allow-drop` exit 2, file unchanged; with it, written with exactly the G29 entry, and that file passes G28's check; the plain gate on a run with the old direction against that baseline | as stated; exit 1, `direction changed` |
| | G31 a `direction` entry with numbers, or with null; a `value` entry with `true`/`false` | exit 2 each |
| Explanations (eval) | `normal_score_explanations`, normal prompts | `explanations_ok` 1.0 ("7 of 7"), `explanations_withheld` 0 |
| Proof (P1, `prove_gate.py`) | explanations suite with `explain_ratio.v900` | `prompt_versions.explain_ratio` 900, `prompts_folder_default` false, output contains `prompt changed: explain_ratio v1 -> v900`. Rows: the two worked `normal_` rows that expect `ok` fail, `normal_score_explanations` fails, the other four pass (404 and 409 come before any model call; `invent_number` and `broken_json` rows expect `withheld` and `unavailable` and still get them) → `rows_passed` 4 of 7 = 0.5714. Gate exit 1 with exactly three FAIL groups: `explanations/rows_passed: 1.0000 -> 0.5714` (+ below pass mark 1.0000), `explanations/explanations_ok: 1.0000 -> 0.0000` (+ below pass mark), `explanations/explanations_withheld: 0.0000 -> 7.0000` (+ above pass mark 0.0000); `not compared:` the eight other suites |
| End to end | Full `run.py --gate` on this branch after the baseline is written, recorded into the scratch database `finsight_evalcheck` by the R20 procedure (create it, `alembic upgrade head` with `DATABASE_URL=…/finsight_evalcheck`, then `DATABASE_URL=…/finsight_evalcheck .venv/bin/python evals/run.py --gate`), never `.env`'s `finsight` | all rows pass, `Gate: PASS (50 metrics compared)` with **no** `better` and **no** `new` line (R21, determinism), one `eval_runs` row in `finsight_evalcheck` with `gate_result` `pass`, `prompts_folder_default` true, and 50 `eval_scores` rows (one per metric of the results file); `finsight` has no `eval_runs` table |

## Tasks

Task 0 is the orchestrator's (evals before code) and is done first. Workers 1 and 2 start together after it; 3 starts when 1 is done (it imports `metrics.py`) and can use task 2's contract before task 2 ends.

**Exception to `worker.md` ("never change anything in `evals/` or the spec"):** tasks 1 and 3 may change only their listed `evals/` code files (`gate.py`, `metrics.py`, `run.py`, the suites' metric reporting, `prove_gate.py`, `baseline.json`, `README.md`); task 0's tests and eval rows stay fixed, and nobody changes the spec. The orchestrator passes this exception to the workers in their task message.

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 (orchestrator) | `evals/tests/conftest.py` (puts `evals/` on `sys.path`), `evals/tests/test_gate.py` (**G1–G27 and G18b**), `evals/tests/test_metrics.py` (R1, R2), `evals/tests/test_run_results.py` (R3–R6, R11, R12), `evals/explanations.py` (the R14 row `normal_score_explanations` with its `explanations_ok` and `explanations_withheld` records), `evals/worse_prompts/explain_ratio.v900.md` (first line `# explain_ratio v900`), and the R20 procedure in `.claude/agents/verifier.md`, `.claude/agents/worker.md` and `.claude/agents/judge.md` (these agent-file edits are done by the orchestrator, not by a worker) | nothing | the tests and the eval row exist and fail (no `gate.py`, no `metrics.py`, no new `run.py` options); the three agent files hold the R20 procedure |
| 1 | `evals/gate.py` (including R19), `evals/metrics.py` | 0 | `python -m pytest evals/tests/test_gate.py evals/tests/test_metrics.py` pass, covering G1–G27 and G18b (and G28–G31, added after the build verifier) |
| 2 | `backend/migrations/versions/<rev>_add_eval_runs.py`, `backend/database/tables.py`, `backend/database/eval_history.py`, `backend/ai/prompts.py`, `backend/ai/settings.py`, `backend/ai/providers.py`, `backend/main.py` and `backend/worker.py` (the start WARNING only), `backend/tests/conftest.py` (also sets `LLM_PROMPTS_FOLDER=""` for the whole test session, so a `.env` value never changes a test), `backend/tests/test_migration_eval_runs.py`, `backend/tests/test_eval_history.py`, `backend/tests/test_ai_prompts.py`, `backend/tests/test_ai_providers.py`, `.env.example` | 0 | all API tests pass; `alembic check` clean on `finsight_test`; R6 (database part), R7, R12, R13 |
| 3 | `evals/run.py`, the metric reporting in `evals/retrieval.py`, `evals/ask.py`, `evals/agent.py` and `evals/multi_agent.py` (no row or assert changed), `evals/prove_gate.py`, `evals/baseline.json`, `evals/README.md`, `docs/architecture.md`, `.github/workflows/checks.yml` | 1 (and 2 for the full run) | `python -m pytest evals/tests/test_run_results.py` passes; full `run.py --gate` passes on `finsight_evalcheck` (R20) with no `better`/`new` lines (R21); the R14 row passes 7 of 7; `prove_gate.py` passes; baseline written as R17; times measured |

The tracker and the root README are the orchestrator's (step 4).

## Known gaps (to copy into the tracker)

- The gate compares with the pull request's **own** `baseline.json`. A PR that lowers the baseline must name each lowered metric in `accepted_drops` (R19 fails CI otherwise), but a PR that does so passes: the reviewer, told to diff the file, must judge it.
- `set_embedding_env` in `run.py` has the same latent pattern R12 fixes: it **removes** `OLLAMA_EMBED_MODEL` for mock runs, and the child's `load_dotenv()` refills it from `.env`. Harmless today (the mock embedding ignores it), but it should set the value instead of removing it; not changed in this spec.
- Determinism (R21) assumes the mock run is repeatable. pgvector's HNSW index search is approximate and its graph depends on insert order, so a retrieval score could in principle move between runs; spec 05 measured three identical runs. If R21 ever shows a `better` or a drop with no code change, this is the first suspect.
- Only mock runs are gated. Ollama runs are recorded (provider `ollama`) but the gate refuses them; a margin for them needs repeated Mac runs (spec 09b).
- The proof uses the mock, which "obeys" a prompt through one fixed rule (R13); it shows the gate works, not that a real model gets worse. A real-model comparison of two prompt versions comes with the judge (09b).
- `prompt_versions` is the highest version of each file, which is what the gateway loads today; a caller that pins an older version would be recorded wrongly.
- The history has no page yet and no clean-up of old rows.
- On a pull request, `git_commit` is GitHub's temporary merge commit, not the branch's last commit.

## Spec check 1 findings (2026-12-22)

| Id | Finding | Fix in this spec |
|---|---|---|
| S1 | `backend/ai/settings.py` calls `load_dotenv()`, which refills a variable that is missing from the environment, so removing `LLM_PROMPTS_FOLDER` let `.env` change an eval. | R12: `run.py` **sets** `LLM_PROMPTS_FOLDER=""` (or the `--prompts-folder` path) in every API and worker it starts; test starts a real backend process with a `.env`-style value present and checks the default folder. Edge cases. Known gap for the same pattern in `set_embedding_env` (`OLLAMA_EMBED_MODEL`). |
| S2 | `.env`'s `DATABASE_URL` is Nilesh's `finsight` dev database, which agents must not migrate or write. | New R20 and Decision "Which database agents record into": scratch database `finsight_evalcheck`, created and migrated by the agent, passed as `DATABASE_URL=…` on the command line, or `--no-record`. Procedure in the end-to-end eval row, R17 and task 3; task 3 owns `.claude/agents/verifier.md`, `worker.md` and `judge.md`. CI uses its own database (R16). |
| S3 | The gate ran after recording, so `gate_result` needed a second write. | New Decision "Order at the end of a run"; R6, R11, "Where the gate lives" and user step 1: results file → gate → record once with its result → print → exit. |
| M1 | A missing baseline had no allowed path for the first `--update-baseline`. | R10 and edge cases: missing allowed only with `--update-baseline`; invalid still exit 2. G22. |
| M2 | "58 metrics compared" did not match the metric table. | User step 1 says 50; the Metrics section counts them (18 + 32); end-to-end row expects 50. |
| M3 | A PR could lower `baseline.json` unnoticed. | New R19 (`--check-baseline-change` against `git show origin/main:evals/baseline.json`, `accepted_drops` needs `kind`/`from`/`to`), CI step in R16, tests G23–G27, review told to diff the file; user step 4; known gap and out of scope reworded. |
| M4 | No check that the baseline is repeatable. | New R21: end-to-end run after the baseline shows no `better`/`new` line; HNSW randomness noted as the risk in Known gaps. |
| M5 | `test_run_results.py` could reach a real database. | R6 and R11: it monkeypatches `is_at_head` and `record_eval_run`. |
| M6 | A worse prompt at v2 would clash with a real future v2. | `evals/worse_prompts/explain_ratio.v900.md`, first line exactly `# explain_ratio v900`; R15, P1, task 0, Decisions. |
| M7 | `LLM_PROMPTS_FOLDER` was too easy to misuse unseen. | R12: absolute path only; one WARNING at API and worker start (`backend/main.py`, `backend/worker.py` added to task 2); `prompts_folder_default` in the results file and `eval_runs`; `--update-baseline` refuses a non-default run (G18b). R13: the mock looks for `NUMBER_RULE` only before the data block, with a test. |
| M8 | Unclear edge rules in metrics and records. | R1: `share` with part > whole raises. R6 and the `eval_scores` contract: `passed` is `value <= pass_mark` for lower-is-better. R3 and `eval_runs.passed`: false when a suite errored. |
| M9 | Ollama recording and old commands were not stated. | Decisions "Recording is required" (Ollama recorded, `gate_result` null) and "Existing commands"; R6; `run.py` contract. |
| M10 | `key_fact_hits` value was "first clean run". | Metrics table and R17: 5 of 17 = 0.2941. |
| M11 | `prepare_database`'s `SystemExit` was not covered by R3. | R3 and edge cases: it stops the whole run, no results file, not recorded, exit 1; test in `test_run_results.py`. |

## Spec check 2 findings (2026-12-22)

| Id | Finding | Fix in this spec |
|---|---|---|
| S4 | The repository is private and the checkout has `persist-credentials: false`, so `git fetch origin main` fails; writing an empty OLD on any `git show` failure would hide that. | R16: a second `actions/checkout` (`ref: main`, `path: main-tree`, sparse `evals/baseline.json`, `persist-credentials: false`); an empty OLD only when `git ls-tree` shows the file absent, any other error fails the step. R19 wording; two edge cases. |
| S5 | Task 0 wrote only G1–G21, but task 1's "done when" needs G22–G27 and G18b. | Task 0 writes G1–G27 and G18b; task 1's "done when" names them. |
| S6 | `worker.md` forbids workers to change `evals/` or the spec, yet task 3 owned the R14 eval row, `test_run_results.py` and the agent files. | The R14 row (`evals/explanations.py`), `test_run_results.py` and the R20 agent-file edits move to task 0 (orchestrator, first). A sentence under Tasks names the one exception: tasks 1 and 3 change only their listed `evals/` code files; task 0's tests and rows stay fixed; the orchestrator passes it to the workers. R20's check column updated. |
| m1 | R20 did not say how to create the database or keep the password unprinted. | R20 and new "R20 procedure": `CREATE DATABASE` through the `postgres` maintenance database; URL built in a subshell from `.env`; one-liner given. |
| m2 | `prompt_versions` could come from `run.py`'s own environment (a `.env` value). | R5: `all_prompt_versions(<folder in effect>)` called explicitly. |
| m3 | A pass mark going from a number to null was not covered. | R8 (d), R10 and R19: it counts as weakened (kind `pass_mark`, `to` null). |
| m4 | Unclear whether `run.py --gate` ran in addition to the existing `run.py` CI step. | R16: it replaces that step. |
| m5 | No way described to lower a baseline from `main`'s values. | R18: README explains `git checkout origin/main -- evals/baseline.json`, then `--update-baseline --allow-drop`. |
| m6 | "in every mode" included modes that return no answer. | R13: "in every mode that answers". |
| m7 | Unclear which metrics an Ollama record holds. | Decision "Recording is required": `rows_passed`, `rows_total` and any named score whose row ran; no Ollama-only scores. |
| m8 | A `.env` `LLM_PROMPTS_FOLDER` could change the API tests. | Task 2: `backend/tests/conftest.py` sets `LLM_PROMPTS_FOLDER=""` for the test session. |
| m9 | The agent-file edits had no owner allowed to change them. | Task 0 notes they are done by the orchestrator. |

## Build verifier findings (2026-12-22)

| Id | Finding | Fix in this spec |
|---|---|---|
| F1 | `--check-baseline-change` and `--update-baseline` judged a metric only by the old direction, so flipping `higher_is_better` in `baseline.json` (for example a lower-is-better count to higher-is-better with pass mark 0) passed with no `accepted_drops` entry. | R10, R19 and the contract: new drop kind `direction` (`from`/`to` true or false), needed in `accepted_drops`; `--update-baseline` refuses it without `--allow-drop`. The gate still fails a run whose direction differs from the baseline's (R8). G28–G31. |
| F2 | The job's measured time (about 23 minutes) was too close to the 25-minute limit. | R16: 30 minutes, with the measured times. |
| F3 | `is_at_head` returned False for a database that could not be reached, so `run.py` said "not at the newest migration". | Contract: `is_at_head` raises on a connection error; `run.py` prints "could not be checked" with the error type only. `test_eval_history.py`. |
| F4 | `verifier.md` named only `lockf`, which does not exist on Linux. | `verifier.md` names `flock -w 900`, as `worker.md` does (agent file, not a spec change). |

## Result

Filled in at the end.
