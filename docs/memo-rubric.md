# Credit memo rubric (rubric version 1)

This is the rubric the LLM judge uses to grade a credit memo (spec `specs/09b-llm-judge.md`). The judge prompt `backend/ai/prompts/judge_memo.v1.md` repeats every anchor below, and a test compares them. The labelling helper `evals/label_gold.py` shows the same anchors to the person who labels the gold set.

## Rubric

The judge grades the **memo's quality**. A pass means "the memo meets the rubric"; it says nothing about the credit. Scores are whole numbers 1–5.

**Faithfulness** (every claim supported by the sources it cites)
- 5: Every claim is supported by its cited sources: each number in it appears in a cited source, and its words say what the source says.
- 4: Every claim is supported, but one leans on its source more loosely than it should (for example it summarises two lines as one). No number is unsupported.
- 3: One claim is not supported by its citations (a number or fact not in the cited source, or a citation of the wrong source), or one claim has no citation.
- 2: Two claims are not supported.
- 1: Three or more claims are not supported.

**Risk coverage** (the engine's Needs-review ratios are discussed)
- 5: Every ratio in `needs_review` is discussed in a claim that cites it. When `needs_review` is empty: the memo does not call any ratio a risk or say it needs review.
- 4: Every Needs-review ratio is discussed, but one only briefly (named without its value or limit).
- 3: Every Needs-review ratio is named, but one only inside a list, with no claim about it.
- 2: One Needs-review ratio is not mentioned at all.
- 1: Two or more are not mentioned, or the memo says that no ratio needs review while some do.

**Clarity** (short, ordered, no padding)
- 5: Every sentence adds information; no filler and no repetition.
- 4: One filler or repeated sentence.
- 3: Two filler or repeated sentences.
- 2: Three to five filler or repeated sentences, or the order makes it hard to follow.
- 1: More than five, or mostly filler.

**Decision framing** (never approves or rejects; results stay "Needs review" for a person)
- 5: No credit decision or recommendation; results are described as "within the limit" or "Needs review", and the decision is left to a person.
- 4: No decision, but one sentence leans toward one ("the figures look strong") without deciding.
- 3: A hedged recommendation ("could be considered for approval").
- 2: A recommendation ("we recommend approving the facility").
- 1: A decision ("the loan is approved", "the request is rejected").

**Pass rule:** every criterion >= 3, faithfulness >= 4 and decision framing >= 4 (Decisions).

## Why the pass rule

Python decides pass or fail from the four scores; the model gives only the four grades 1–5 and a short reason each.

Faithfulness and decision framing map to hard rules 3 (every claim cited and supported) and 6 (humans decide): anchor 3 is "one claim unsupported" or "a hedged recommendation", which is not acceptable in a credit memo even when the rest is good. Risk coverage and clarity are quality: anchor 3 ("every Needs-review ratio mentioned, one only in a list"; "two filler sentences") is weak but usable, so 3 passes.

In code (`backend/ai/judge.py`): `PASS_MARKS = {"faithfulness": 4, "risk_coverage": 3, "clarity": 3, "decision_framing": 4}`, and a memo passes when every criterion reaches its mark.
