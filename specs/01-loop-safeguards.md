# 01: Loop safeguards for the agents

- **Status:** Merged (https://github.com/claudenilesh-ux/FinSight-AI/pull/2)
- **Roadmap item:** Development workflow (not a product phase). Prepares Phase 7
- **Branch:** `feat/01-loop-safeguards`

## Goal

An agent can get stuck: it runs the same failing command again, or it fixes one thing and breaks another. This feature notices that, stops the loop and says why, so time and tokens are not wasted. The rules are plain Python, not an agent's own opinion.

This spec covers the agents that **build** FinSight. The agents **inside** FinSight (Phase 7) need the same four safeguards. They do not exist yet, so this spec only writes the requirement into the roadmap.

## The four safeguards

| Asked for | What it does here |
|---|---|
| Repeated action detection | A hook blocks an agent's 4th identical action when it has changed nothing in between |
| Adaptive budgets | A feature starts with a small number of rounds, and earns one more each time problems go down |
| Progress monitoring | Every round is logged: what failed, what was fixed, what came back |
| Termination conditions | A round log ends with one of five clear reasons, never "keep trying" |

One **round** is a check (verifier, judge or GitHub review) that found problems. A check that finds nothing is **clean** and uses no round. All checks of a feature share one log.

The three checks look for different things, so each has its own budget and is compared only with itself. A **stage** is one check's rounds until that check is clean. Then its budget and comparison start again. *(Changed on 2026-12-21 after the GitHub review: before, any clean check restarted everything, so the limits hardly ever applied to the judge and the review.)*

## User steps

1. Nilesh approves a spec. The orchestrator starts the round log with the feature's size.
2. After each check, the orchestrator adds the problems that are still open. The tool answers CONTINUE or STOP with the reason.
3. On STOP, Nilesh gets the reason, the table of rounds and what is still open. If he says to go on, the orchestrator uses `resume`.
4. Nilesh can look at any time: `.venv/bin/python .claude/loop/rounds.py show 01`.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | A subagent's 4th identical call since its last reset is blocked, and the agent is told to change its approach or report being stuck. Every attempt counts, also failed and blocked ones | Test, and a real subagent |
| R2 | A successful `Edit` or `Write` by the same agent resets its counts for `Bash`, `Read`, `Grep` and `Glob`, so testing again after a fix is always allowed | Test |
| R3 | Counts for `Edit` and `Write` never reset, so the same edit made a 4th time is blocked | Test |
| R4 | Each agent is counted separately. The main session, where Nilesh works, and the orchestrator are never blocked | Test |
| R5 | If the hook fails (bad input, damaged file, missing script), the action is allowed. Bad input exits with code 1, which shows a warning. A damaged count file starts again from zero | Test, also from `backend/` and with the script missing |
| R6 | Each stage starts with a budget by size: S 3, M 4, L 5 rounds | Test |
| R7 | A round with fewer open problems than the best round of its stage adds 1 to the budget, up to 6 rounds in a stage. A feature never has more than 12 rounds | Test |
| R8 | Each round shows its open, fixed, new and returned problems | Test |
| R9 | The log ends with exactly one reason from the table below. After that only `show` and `resume` work. `resume` is used only after Nilesh's yes: it keeps the history and the open problems, and starts new budgets, with the 12 rounds and the returned problems counted from zero | Test |
| R10 | Every agent file has a `maxTurns` limit. `orchestrator.md` says: resume it once; a second limit means `stop`; an answer without a clear PASS or FAIL counts as not passed | Reading the files, and `claude` loads them |
| R11 | `orchestrator.md` and `docs/workflow.md` use the round log in place of "three rounds". The verifier and the judge wait with one command, not by asking repeatedly. `judge.md` also checks `test_loop.py` for weakened tests | Reading the files |
| R12 | `docs/roadmap.md` (Phase 7) and `docs/architecture.md` (2.6) require the four safeguards for the app's own agents | Reading the files |

### When a loop ends

Checked in this order after every round:

| Reason | Rule |
|---|---|
| `DONE` | The GitHub review is clean, the verifier and the judge have each been clean at least once, and no check has open problems. The review must come last, so that it has seen every fix |
| `REPEATED` | A problem came back for the 2nd time after it was fixed |
| `NO_PROGRESS` | Two rounds in a row without fewer open problems than the best round of the stage |
| `BUDGET` | All rounds of the stage, or all 12 rounds, are used |
| `BLOCKED` | The orchestrator needs a decision, access or a missing file, and calls `stop` |

## Edge cases

- First round of a stage: there is nothing to compare with. It is the first "best round" and does not add to the budget.
- One problem fixed and a different one found: the number is the same, so this is not progress.
- A problem returns for the first time: it is shown, and the loop continues. For the 2nd time: `REPEATED`, even if there are fewer open problems.
- A clean check marks only its own problems as fixed. The judge's problems stay open until the judge has looked again.
- A check that never ran has no open problems, but it is not clean. A clean review alone is never `DONE`. A clean check from before `resume` still counts. *(Added on 2026-12-21 after the GitHub review.)*
- A problem has returned when it was open before, no check had it open any more, and a check reports it again.
- The last allowed round makes progress: the budget grows first, then the check for `BUDGET` runs, so the loop continues unless a limit of 6 or 12 is reached.
- The same problem id twice in one round counts once. Ids are compared without spaces at the ends and without capital letters.
- `add`, `stop`, `resume` or `show` before `start`, a second `start`, an unknown size or check, `add` or `stop` after the end, `resume` before the end: a clear error, and the log does not change.
- `add` with no `--open` at all: an error. No open problems must be written as `--open none`, so a forgotten list never counts as clean. An empty text, or `none` together with an id, is also an error. Ids cannot contain a comma or `|`.
- Failed GitHub checks and the AI review of the same commit are logged together, as one `review`. A review finding that was shown to be wrong is left out.
- Another worker changed a file, or the agent changed one through `Bash`: this does not reset the count. The blocked agent reports it, and the orchestrator decides.
- An agent that is resumed keeps its counts.
- Several calls at the same moment: a file lock makes sure that each one is counted.

## Shared contract

```
.venv/bin/python .claude/loop/rounds.py start 01 --size M
.venv/bin/python .claude/loop/rounds.py add 01 --check verifier --open "R3, test_login"
.venv/bin/python .claude/loop/rounds.py stop 01 --why "needs a decision about passwords"
.venv/bin/python .claude/loop/rounds.py resume 01 --why "Nilesh chose option 2"
.venv/bin/python .claude/loop/rounds.py show 01
```

- `--check` is `verifier`, `judge` or `review`.
- The last line printed is `CONTINUE (2 rounds left)`, `CONTINUE (verifier is clean)` or `STOP: NO_PROGRESS`. Exit code 0 for both, 2 for wrong use.
- Problem ids are a requirement id, an eval name, a test name, or a short name for a review finding. The same problem keeps the same id in every round.
- Logs: `.claude/loop/runs/01.json`, ignored by Git. The final table is copied into the spec's Result.
- Hook: `.claude/settings.json` runs `.claude/loop/guard.py` before and after `Bash`, `Read`, `Grep`, `Glob`, `Edit` and `Write`. The path starts with `"$CLAUDE_PROJECT_DIR"` in quotes, because the folder name has a space. The command first checks that the script exists, because Python also uses exit code 2 for a missing file and that would block everything. The hook blocks with exit code 2 and the reason on stderr. It acts only when the input has an `agent_id` and the agent is not the orchestrator.
- Same input means: for `Bash`, the same `command` without spaces at the ends (the description does not count). For other tools, the whole input.
- The hook stores only a fingerprint (hash) of each action in the computer's temporary folder, never the command or file text.
- `maxTurns`: worker 80, verifier 80, judge 50, memory 20, orchestrator 150.
- For the tests, `LOOP_RUNS_DIR` and `LOOP_COUNTS_DIR` replace the two folders.
- Feature numbers contain only letters, digits and `-`, because they become a file name.
- Python standard library only.

## Out of scope

- Limits on tokens, money or minutes. Claude Code does not give a hook the token count.
- The same action written in a slightly different way.
- Browser actions, where repeating a click can be normal.
- Safeguards inside the FinSight app. They get their own spec in Phase 7.

## Evals

The product evals check the API, so they do not fit here. These cases are tests in `.claude/loop/test_loop.py`, and `checks.yml` runs them on every pull request. The orchestrator writes them before the code, and workers may not change them.

| Suite | Case | Expected result |
|---|---|---|
| Correctness | Size M: verifier {a, b, c}, verifier {a}, verifier clean, judge clean, review clean | 3 left, 3 left (budget now 5), CONTINUE twice, `DONE` |
| Correctness | Size S: {a, b, c, d, e}, {b, c, d, e}, {c, d, e}, {d, e}, {e}, {e} | Budget grows from 3 to 6, then `BUDGET` after round 6 |
| Correctness | Size S: {a}, {b}, {c} | `NO_PROGRESS` after round 3. It comes before `BUDGET` |
| Correctness | Size L: {a, b, c}, {b, c}, {a}, {b}, {a} | Returned: `a` in round 3, `b` in round 4, `a` in round 5. Then `REPEATED` |
| Correctness | Size L: {a, b, c, d, e}, {b, c, d, e}, {a, b, c}, {b, c}, {a} | `REPEATED` after round 5, although the problems went down |
| Correctness | Size M: {a}, {a} | CONTINUE (2 rounds left) |
| Correctness | Size S: verifier {a}, clean, judge {b, c}, verifier clean, judge clean, review {d, e, f}, review clean | CONTINUE each time, then `DONE` |
| Correctness | Size M: judge {a}, verifier {b, c}, verifier {b} | The verifier made progress: CONTINUE (3 rounds left) |
| Correctness | Size S: review {a}, verifier clean, review {b}, verifier clean, review {c} | `NO_PROGRESS`: a clean verifier does not restart the review |
| Correctness | Verifier clean, judge {a}, review clean, judge clean, review clean | CONTINUE four times, then `DONE` |
| Correctness | Review clean, verifier clean, review clean, judge clean, review clean | CONTINUE four times, then `DONE` |
| Correctness | Judge clean, review clean, verifier clean, review clean | CONTINUE three times, then `DONE` |
| Correctness | Size S: a new problem and a clean verifier check, again and again | `BUDGET` after the 12th problem |
| Edge cases | One test for each line of the edge case list | As written there |
| Edge cases | Same command 3 times, an edit, then 3 times again | Never blocked |
| Edge cases | Same command 4 times, by two agents, 2 each | Never blocked |
| Edge cases | Same command 4 times with a different description each time | The 4th is blocked |
| End to end | A real subagent is asked to run `echo same` five times | The 4th call is blocked, and the agent reports the reason. *(Nilesh postponed the second half on 2026-12-21, see Result.)* |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `.claude/loop/rounds.py` | nothing | Its tests pass |
| 2 | `.claude/loop/guard.py`, then `.claude/settings.json` | nothing | Its tests pass and the end-to-end case works |
| 3 | `.claude/agents/*.md`, `docs/workflow.md`, `docs/roadmap.md`, `docs/architecture.md`, `.github/workflows/checks.yml`, `.gitignore`, `docs/finsight-ai-progress.md` | nothing | R10 to R12, the new tests run in `checks.yml`, the round logs are ignored by Git, and the tracker is updated |

## Result

- **End to end:** run with the real Claude Code, the real hook and a `worker` agent. A small local program played the AI model, because the command line was signed out. Calls 1 to 3 ran, calls 4 and 5 were blocked, and the agent received the reason. **Postponed by Nilesh on 2026-12-21:** the second half, "the agent reports the reason", because the scripted model only answered "finished". To test it, start Claude Code in this folder, sign in, and ask a `worker` to run `echo same` five times.
- **Evals:** all correctness and edge cases passed, 63 tests in total.
- **Tests to add with the next feature:** a problem that two checks have open at the same time does not count as returned, and a successful `Bash` call does not reset the counts. The code is right in both cases.
- **Known gaps:** see `docs/workflow.md`, "When agents get stuck". The round log has no file lock, so results are logged one at a time.

The round log. `e2e-1` is the postponed test:

| Round | Step | Details | Answer |
|---|---|---|---|
| 1 | verifier | Open: p1-tracker, p2-docs, p3-lock, p4-table, p5-fallback, p6-test; Fixed: none; New: p1-tracker, p2-docs, p3-lock, p4-table, p5-fallback, p6-test; Returned: none | CONTINUE (3 rounds left) |
| - | verifier | Open: none; Fixed: p1-tracker, p2-docs, p3-lock, p4-table, p5-fallback, p6-test; New: none; Returned: none | CONTINUE (verifier is clean) |
| 2 | judge | Open: e2e-1, tracker-1, w1-resume-test, w2-lock-test; Fixed: none; New: e2e-1, tracker-1, w1-resume-test, w2-lock-test; Returned: none | CONTINUE (3 rounds left) |
| 3 | judge | Open: e2e-1; Fixed: tracker-1, w1-resume-test, w2-lock-test; New: none; Returned: none | CONTINUE (3 rounds left) |
| 4 | review | Open: shared-comparison, limits-reset, table-too-late; Fixed: none; New: shared-comparison, limits-reset, table-too-late; Returned: none | CONTINUE (3 rounds left) |
| 5 | verifier | Open: spec-row-119; Fixed: none; New: spec-row-119; Returned: none | CONTINUE (3 rounds left) |
| 6 | review | Open: shared-review-log, done-unseen; Fixed: shared-comparison, limits-reset, table-too-late; New: shared-review-log, done-unseen; Returned: none | CONTINUE (3 rounds left) |
| 7 | review | Open: done-without-checks; Fixed: shared-review-log, done-unseen; New: done-without-checks; Returned: none | CONTINUE (3 rounds left) |
| 8 | verifier | Open: verifier-clean-untested, e2e-1; Fixed: spec-row-119; New: verifier-clean-untested; Returned: none | CONTINUE (2 rounds left) |
| 9 | verifier | Open: e2e-1; Fixed: verifier-clean-untested; New: none; Returned: none | STOP: NO_PROGRESS |
| - | resume | Nilesh postponed the live-model test (e2e-1) and approved the merge | CONTINUE (4 rounds left) |
| - | verifier | Open: none; Fixed: e2e-1; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: e2e-1; New: none; Returned: none | CONTINUE (judge is clean) |
| - | review | Open: none; Fixed: done-without-checks; New: none; Returned: none | STOP: DONE |
