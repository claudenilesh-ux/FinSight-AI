# Mistakes to avoid

Every agent reads this before starting. The memory agent adds to it. Newest first.

Format: **Rule.** What went wrong, and where it was found (date).

- **Before combining two figures, check that they come from the same company, the same kind of financial document and the same period.** A balance sheet of one company was combined with another's cash flow, a quarter's profit with a year's revenue, and a policy's example profit with real revenue, all without a warning. Found by Nilesh's review (2026-12-21).

- **Treat "never checked" and "checked, nothing found" as two different results.** The round log said `DONE` although the verifier and the judge had never run. Found by the GitHub review (2026-12-21).
- **Give every part of a condition its own test, and break each part once to see that test fail.** The verifier half of the `DONE` rule could be deleted and all tests still passed. Found by the verifier (2026-12-21).
- **When adding amounts from two sources, check that both use the same unit.** Statements headed `AED 000` were read as plain AED, so the new loan ratio was 1,000 times too low. Found by code review (2026-12-21).
- **Run API tests through the lock in `.claude/agents/worker.md`.** All API tests empty the same `finsight_test` database, so two runs at the same time break each other. Found while designing this workflow (2026-12-21).
- **Write simple code, not only commented code.** Compact code with lambdas and nested conditions was too hard to follow and had to be rewritten. Reported by Nilesh (2026-12-21).
