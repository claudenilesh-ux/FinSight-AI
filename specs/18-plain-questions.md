# 18: Plain questions, loan request facts and small spelling mistakes

- **Status:** Approved (light path: one build verifier). Built together with the repayment questions in PR 64.
- **Roadmap item:** Phase 6 follow-up (spec 06, question routing)
- **Branch:** `fix/repayment-questions`

## Goal

The analyst can ask in everyday words, also with a small typing mistake, and gets the calculated value or the fact of the case instead of "The most relevant passages found do not answer this question".

Asked by Nilesh on 2026-12-30: "when this load request came?" and "Are its customers paying late?".

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | The question shown next to each ratio in the results table, and close wordings, route to that ratio (`rag/plain_questions.py`; debt service coverage is in `rag/repayment.py`). | `test_plain_questions.py`, ask eval |
| R2 | Such an answer has the value, the sample limit and the result, then one sentence with the amounts it is calculated from, citing their pages. All from Python. Never a yes or a no. | `test_ask.py`, ask eval |
| R3 | A new route `case` answers when the request came, the amount, the term, the interest rate and the company (`rag/case_questions.py`, `rag/case_answers.py`). No model and no search. One citation of the new kind `case`. | same |
| R4 | The date sentence says when the case was created in FinSight, in UTC, and that the day the company sent its request is not stored. A case without a term or a rate says so. | `test_ask.py` |
| R5 | A question counts for R1 and R3 only when the whole sentence fits a pattern (`rag/sentence_patterns.py`), so the order of the words and who does what count. The repayment questions use the same patterns. (Changed after the build verifier, 2026-12-30: a list of known words answered "Does the company pay its customers late?" with the overdue share.) "Which customers pay late?", "When was the bank loan received?" and "Why was the loan requested?" search the documents. | `test_plain_questions.py` |
| R6 | When a question would go to the documents, the router tries once more with small mistakes repaired (`rag/spelling.py`): one letter changed, missing, extra or swapped, the same first letter, and only one possible word. The company name, numbers, plurals and a list of real words are never changed. | same |
| R7 | A repair is used only when the repaired question gets another route. Then the answer carries `read_as` and the panel shows "Read as: ...". Otherwise the documents are searched with the question exactly as written. | same, `case-ask.spec.ts` |
| R8 | Decision words come first, before and after a repair: "Is this load aproved?" is refused. Known gap: a mistyped decision word under 7 letters ("grantd") is not repaired and searches the documents. | same |

## Shared contract

`Answer.read_as: string | null`; `Answer.route` and `Citation.kind` get the value `case`. No table change.

## Out of scope

Spelling in questions for the documents, other languages, a language model as the router, and storing the day the company sent its request.
