# Mistakes to avoid

Every agent reads this before starting. The memory agent adds to it. Newest first.

Format: **Rule.** What went wrong, and where it was found (date).

- **When adding amounts from two sources, check that both use the same unit.** Statements headed `AED 000` were read as plain AED, so the new loan ratio was 1,000 times too low. Found by code review (2026-12-21).
- **Run API tests through the lock in `.claude/agents/worker.md`.** All API tests empty the same `finsight_test` database, so two runs at the same time break each other. Found while designing this workflow (2026-12-21).
- **Write simple code, not only commented code.** Compact code with lambdas and nested conditions was too hard to follow and had to be rewritten. Reported by Nilesh (2026-12-21).
