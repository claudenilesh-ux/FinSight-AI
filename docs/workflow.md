# How a feature is built

```mermaid
flowchart TD
  ASK[Nilesh asks for a feature] --> O[Orchestrator writes the spec]
  O --> OK1{Verifier passes the spec}
  OK1 --> EV[Orchestrator writes the evals]
  EV --> W1[Worker 1] & W2[Worker 2]
  W1 & W2 --> V{Verifier}
  V -- problems --> W1
  V -- pass --> J{Judge grades with the evals}
  J -- fail --> W1
  J -- pass --> PR[Push feat branch, open pull request]
  PR --> R{Checks and GitHub review}
  R -- findings --> W1
  R -- clean --> M[Memory agent logs the mistakes]
  M --> OK2{Nilesh approves the merge}
  OK2 --> MAIN[main]
```

## Start one

Open the `FinSightAI` folder in Claude Code and type:

```
/feature Login: an analyst signs in and sees only their own cases
```

To continue later, name the spec: `/feature continue specs/01-login.md`.

## Spec approval

Nilesh's rule (2026-12-21): a spec counts as approved once the verifier passes it, and the build starts at once. He still sees the spec, and he can stop or change it at any time. Merging (Nilesh's rule, 2026-12-21): Claude owns the merge. A feature is merged once the verifier, the judge (where the path has one), all tests and evals, the GitHub checks and the GitHub review on the newest commit are clean, and then the next feature in the build order starts. Steps that need Nilesh's Mac, such as a real Ollama run, are listed for him and do not block the rest.

## The faster process (from spec 07 on)

Nilesh chose this on 2026-12-22, because later check rounds mostly found small things while a feature took hours. It applies to every feature after spec 06 and replaces the round counts below where they differ:

1. **Spec:** one verifier check. A second check only if the first finds something serious (High, or a Medium that changes the design, the evals or a hard rule).
2. **Build check:** one verifier round. Fix what is serious; write small findings (Low, wording, nice-to-have) into the tracker's Known gaps or a follow-up list instead of starting another round.
3. **Judge:** still runs for AI features and size L, once. A lost point that is a real bug is fixed; the fix is checked by rerunning only what it touched.
4. **Pull request:** one GitHub review (`/code-review`). Fix serious findings; small ones are noted for later. A second review only if a fix changed more than the lines the finding named.
5. **Never skipped:** all API tests, web tests and evals pass, and the GitHub checks are green on the newest commit, before every merge.
6. **Full process** (the round budgets in "Loop safeguards") only for risky parts: case isolation, untrusted document text (prompt injection), money and ratio numbers, and database migrations.

The trade-off, accepted by Nilesh: a few small bugs may get through and are fixed later.

## Small features: the quick path

Nilesh chose this on 2026-12-21, so small features ship faster. A small feature has size S or M in the round log: one to three tasks, no AI code, no new table. For these:

1. The spec is still written and approved, and the evals are still written first.
2. One verifier checks the work. It also runs the evals, so no separate judge is started.
3. One GitHub review. Fix real findings, then merge on Nilesh's yes.

Large features (size L) and every AI feature keep the full path with a separate judge.

## Who does what

| Role | File | Job | Cannot |
|---|---|---|---|
| Orchestrator | `.claude/agents/orchestrator.md` | Spec, evals, task split, branch, pull request | Write feature code |
| Workers | `.claude/agents/worker.md` | Code and tests for one task, several at a time | Change the evals or the spec |
| Verifier | `.claude/agents/verifier.md` | Reads the code, runs all tests, uses the real app | Fix anything |
| Judge | `.claude/agents/judge.md` | Runs the evals and grades every requirement | Fix anything |
| Memory | `.claude/agents/memory.md` | Adds lessons to `.claude/rules/mistakes.md`, which every session loads | Change any other file |

The builder never grades its own work. That is why the verifier and the judge are separate agents that start with no knowledge of how the code was made.

Workers share one folder and one branch, so there is nothing to merge between them. This is safe because every file belongs to one task only.

## What Nilesh decides

1. **The spec.** A yes also allows commits and pushes on that feature's branch, and its pull request.
2. **The merge.** Always a separate yes, after the verifier, the judge, the checks and the review have passed.

## When agents get stuck

Agents can run in circles: the same command again, or a fix that breaks something else. Two small Python programs in `.claude/loop/` prevent this. They follow fixed rules, so no agent decides for itself that it may go on.

| Safeguard | How it works |
|---|---|
| Repeated action detection | `guard.py` runs before every command, read, search and edit of an agent. The same action a 4th time is blocked. A successful edit resets the count for commands, reads and searches, so testing again after a fix is fine. The same edit is not reset. Your own session is never blocked |
| Adaptive budgets | The verifier, the judge and the GitHub review each have their own budget: 3 rounds for a small feature, 4 for a medium one and 5 for a large one. A round is a check that finds problems. Fewer open problems than in that check's earlier rounds earns one more, up to 6. When a check is clean, its budget starts again. No feature gets more than 12 rounds in total, unless Nilesh says to go on |
| Progress monitoring | `rounds.py` logs each round: open, fixed, new and returned problems |
| Termination conditions | The loop ends with one reason: `DONE` (all three checks are clean, the GitHub review last), `REPEATED` (a problem came back twice), `NO_PROGRESS` (two rounds without fewer problems), `BUDGET` (no rounds left) or `BLOCKED` (you must decide) |

Look at a feature's rounds at any time:

```bash
.venv/bin/python .claude/loop/rounds.py show 01
```

Each agent also has a limit on its number of steps (`maxTurns` in its file).

What this does not catch: the same action written a little differently, repeated browser clicks, and the use of tokens or money. The block works only when Claude Code was started in the `FinSightAI` folder. The round log is only as honest as the orchestrator that fills it in: compare it with the verifier's and the judge's reports if a result looks too good.

## GitHub review

Two things look at every pull request:

1. **Checks** (`.github/workflows/checks.yml`): all tests, the build and the evals. No AI.
2. **AI review.** Until a GitHub reviewer is connected, the orchestrator runs `/code-review` with `--comment` on the pull request, which posts the findings there. A connected reviewer replaces this step.

Every new push needs a new review, because a review only covers the commit it looked at. The one exception is the last commit, which changes only `mistakes.md` and the Result in the spec. It needs green checks but no new review. The round log decides when to stop.

GitHub cannot block a merge on this private repository without a paid plan, so the merge rule depends on the agents and on Nilesh.
