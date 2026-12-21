# Mistakes to avoid

Every agent reads this before starting. The memory agent adds to it. Newest first.

Format: **Rule.** What went wrong, and where it was found (date).

- **Run API tests through the lock in `.claude/agents/worker.md`.** All API tests empty the same `finsight_test` database, so two runs at the same time break each other. Found while designing this workflow (2026-12-21).
- **Write simple code, not only commented code.** Compact code with lambdas and nested conditions was too hard to follow and had to be rewritten. Reported by Nilesh (2026-12-21).
