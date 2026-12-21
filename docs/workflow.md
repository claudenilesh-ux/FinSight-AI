# How a feature is built

```mermaid
flowchart TD
  ASK[Nilesh asks for a feature] --> O[Orchestrator writes the spec]
  O --> OK1{Nilesh approves the spec}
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

## GitHub review

Two things look at every pull request:

1. **Checks** (`.github/workflows/checks.yml`): all tests, the build and the evals. No AI.
2. **AI review.** Until a GitHub reviewer is connected, the orchestrator runs `/code-review` with `--comment` on the pull request, which posts the findings there. A connected reviewer replaces this step.

Every new push needs a new review, because a review only covers the commit it looked at. The one exception is the memory agent's commit, which changes only `mistakes.md` and needs green checks but no new review. After three rounds the orchestrator stops and asks.

GitHub cannot block a merge on this private repository without a paid plan, so the merge rule depends on the agents and on Nilesh.
