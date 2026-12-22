# Mistakes to avoid

Every agent reads this before starting. The memory agent adds to it. Newest first.

Format: **Rule.** What went wrong, and where it was found (date).

- **Check a value against the storage type's real limits (float32 maximum for pgvector), not only NaN and infinity, and catch the `OverflowError` of huge integers.** A 1e39 vector value passed the check and failed every save. Found by the GitHub review (2026-12-22).
- **A database error caused by the data itself (`DataError`) counts a try; give the try back only when the database itself failed.** A refused vector gave its try back and retried forever. Found by the GitHub review (2026-12-22).
- **Map a client library's base error class (`httpx2.HTTPError`) plus the errors outside it (`InvalidURL`), and give the gateway a last catch that logs the attempt.** `DecodingError` and a bad URL escaped as a 500 with no log line. Found by the GitHub review (2026-12-22).
- **Test a heading pattern against real column-header rows (dates, years).** "31 December 2025 31 December 2024" was read as a numbered section heading. Found by the GitHub review (2026-12-22).
- **Never break ties by a random UUID; use a stable key such as upload time, with the id only as the last resort.** Eval scores changed from run to run. Found by the verifier (2026-12-22).
- **Never loosen a limit the spec sets to make a flaky test pass; keep the spec's number and make the failure message show the cause.** A 20 s check was raised to 40 s without changing the spec. Found by the judge (2026-12-22).
- **In pytest, the last `caplog.set_level` call also sets the capture level, so set the lowest level last.** A gateway INFO line was missing from a test's capture. Found by a worker (2026-12-22).
- **Count a retry only when the work really starts, not while a job waits for its turn.** A worker restart while files waited would have used up their tries and failed good files. Found by the GitHub review (2026-12-22).
- **Make the queue's job timeout cover the whole job: the wait for a turn, every pool start, the read and the database work.** A too-short arq backstop failed the job with no retry. Found by the GitHub review (2026-12-22).
- **Sort library errors by listing the few that mean "the computer failed" (out of memory, try later, abort); treat every other one as bad input.** The first list named bad-input errors, was too narrow, and sent damaged files to "try again". Found by the GitHub review (2026-12-22).
- **Handle a library's plain `RuntimeError` with an error code in its message ("code=7: ...") as well as its own error classes.** Some helpers raise only that, so it slipped past the error sorting. Found by the verifier (2026-12-22).
- **Fuzz every reader of an untrusted file, not only the quick check in front of it.** A page count the check accepted still named pages the parallel reader could not load (IndexError). Found by the verifier (2026-12-22).
- **Send back from a process pool only a small error of your own that names the error type (never file text).** Library exceptions that cannot be pickled could not come back from the pool. Found by a worker (2026-12-22).
- **When a test database reports the 1600-column limit, rebuild it with `alembic downgrade base`.** Migration tests add and drop columns on every run, and dropped columns still count. Found by a worker (2026-12-22).
- **Check log output in a real running server (uvicorn), not only with `caplog`.** Gateway info lines passed caplog tests but never showed, because the root logger stays at WARNING under uvicorn. Found by the verifier (2026-12-21).
- **Give every item of an allow or deny list its own test, including spacing variants.** The number check missed `mn`, `lakh`, `crore` and allowed only one space; no test covered each word. Found by the verifier (2026-12-21).
- **Make an endpoint without a body model refuse any request body.** An endpoint that "takes no body" silently accepted JSON. Found by the verifier (2026-12-21).
- **Make each model retry different: tell the model what was wrong and change the temperature or seed.** A deterministic model (temperature 0, fixed seed) returned the same bad answer on every retry. Found by the GitHub review (2026-12-21).
- **Give the model the engine's decision in words ("Needs review"); never ask it to compare a value with a limit.** The model compared a rounded value itself and could contradict the engine (hard rule 2). Found by the GitHub review (2026-12-21).
- **State every output limit (length, count, format) in the prompt and name the broken limit in the repair note.** A 600-character limit was enforced but not in the prompt, so long valid answers failed every retry. Found by the GitHub review (2026-12-21).
- **Make a test assert its setup worked instead of skipping quietly; a test PDF needs a currency heading to produce ratios.** A tiny PDF without one gave no ratio, and the test skipped silently. Found by a worker (2026-12-21).
- **Put guards (busy, already running) in the action method; keep values that are only shown free of guards.** A displayed value returned nothing during a delete as a "second guard", so a picked file looked forgotten. Found by the verifier (2026-12-21).
- **Clear old errors and messages at the start of every attempt, not only when a dialog opens.** A successful retry still showed the error from the failed try. Found by the GitHub review (2026-12-21).
- **Give each health check of an outside service its own unpooled connection with a connect timeout and a query timeout, set after parsing the URL.** The check reused a pooled connection, so `connect_timeout` did not apply and it could hang for minutes. Again: options in a Redis URL (`?socket_timeout=60`) override keyword arguments in redis-py. Found by the GitHub review (2026-12-21, again 2026-12-22).
- **In UI tests, find elements inside a named container or by their text, never "the first form" or "the first button".** A helper broke when the screen gained a second form. Found by a worker (2026-12-21).
- **Run `alembic check` against the `finsight_test` database, not the default `.env` one.** The dev database may not be at head, so the check gives a false result there. Found by a worker (2026-12-21).
- **Before combining two figures, check that they come from the same company, the same kind of financial document and the same period.** A balance sheet of one company was combined with another's cash flow, a quarter's profit with a year's revenue, and a policy's example profit with real revenue, all without a warning. Found by Nilesh's review (2026-12-21).

- **Treat "never checked" and "checked, nothing found" as two different results.** The round log said `DONE` although the verifier and the judge had never run. Found by the GitHub review (2026-12-21).
- **See a test fail before trusting it: break each part of a condition once, and reproduce a reported bug with a failing test before fixing it.** The verifier half of the `DONE` rule could be deleted and all tests still passed (verifier). Again: a review reported a 500 on double delete, but a test showed 204 then 404, so there was nothing to fix (GitHub review) (2026-12-21, again 2026-12-21).
- **When adding amounts from two sources, check that both use the same unit.** Statements headed `AED 000` were read as plain AED, so the new loan ratio was 1,000 times too low. Found by code review (2026-12-21).
- **Run API tests through the lock in `.claude/agents/worker.md`.** All API tests empty the same `finsight_test` database, so two runs at the same time break each other. Found while designing this workflow (2026-12-21).
- **Write simple code, not only commented code.** Compact code with lambdas and nested conditions was too hard to follow and had to be rewritten. Reported by Nilesh (2026-12-21).
