# How features are built

Every new feature follows `docs/workflow.md`: spec, approval, workers, verifier, judge, pull request, GitHub review, merge. Do not write feature code without an approved spec in `specs/`. A spec is approved once the verifier passes it, and a pull request is merged once all checks and the review are clean (Nilesh's rule, 2026-12-21). Nilesh starts one with `/feature`. Small fixes and documentation do not need a spec.
