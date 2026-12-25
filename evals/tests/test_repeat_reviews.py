# The repeated reviews (evals/repeat_reviews.py), without a real model or a database.

import json

import pytest

import repeat_reviews
import run
from ai.gateway import ModelOutputError
from ai.providers import ProviderAnswer
from multi_agent import NO_RISKS_TEXT


def memo_with(texts: list[str]) -> dict:
    claims = []
    for text in texts:
        claims.append({"text": text})
    return {"sections": [{"section": "document_findings", "claims": claims}]}


def test_the_verdicts_of_case_a():
    assert repeat_reviews.verdict_of_a(None) == "unfinished"
    assert repeat_reviews.verdict_of_a(memo_with([NO_RISKS_TEXT])) == "wrong"
    assert repeat_reviews.verdict_of_a(memo_with(["Customers owe % of it."])) == "wrong"
    assert repeat_reviews.verdict_of_a(memo_with(["The line is secured."])) == "finished"


def test_the_verdicts_of_case_n():
    assert repeat_reviews.verdict_of_n(None) == "unfinished"
    assert repeat_reviews.verdict_of_n(memo_with(["Short-term loan"])) == "wrong"
    assert repeat_reviews.verdict_of_n(memo_with([NO_RISKS_TEXT])) == "finished"


def test_one_unfinished_run_of_five_is_allowed():
    repeat_reviews.check_verdicts("A", ["finished"] * 4 + ["unfinished"])


@pytest.mark.parametrize(
    "verdicts",
    [[], ["finished"] * 3 + ["unfinished"] * 2, ["finished"] * 4 + ["wrong"]],
)
def test_too_many_unfinished_or_one_wrong_run_fails(verdicts):
    with pytest.raises(AssertionError):
        repeat_reviews.check_verdicts("A", verdicts)


def test_the_number_of_repeats(monkeypatch):
    monkeypatch.setenv("EVAL_REVIEW_REPEATS", "")
    assert repeat_reviews.repeats() == 5
    monkeypatch.setenv("EVAL_REVIEW_REPEATS", "3")
    assert repeat_reviews.repeats() == 3
    for bad in ["0", "11", "many"]:
        monkeypatch.setenv("EVAL_REVIEW_REPEATS", bad)
        with pytest.raises(ValueError):
            repeat_reviews.repeats()


# A writer that answers with these document claims, one list per draft.
class FakeWriter:
    name = "fake"
    model = "fake"

    def __init__(self, drafts: list[list[str]]):
        self.drafts = list(drafts)
        self.prompts = []

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        self.prompts.append(prompt)
        document_id, page = repeat_reviews.PERCENT_PAGE
        claims = []
        for text in self.drafts.pop(0):
            citation = {"document_id": str(document_id), "page": page}
            claims.append({"template": text, "citations": [citation]})
        answer = {"sections": [{"section": "document_findings", "claims": claims}]}
        return ProviderAnswer(text=json.dumps(answer), tokens_in=1, tokens_out=1, model="fake")


GOOD = [
    "The five largest customers owe forty-six percent of the amounts due from customers at year end.",
    "One contractor, Al Waha Builders, alone accounts for eighteen percent of that balance.",
]
CUT = ["The five largest customers owe % of the amounts due from customers at year end."]


def test_the_percent_lines_reach_the_writer_in_words():
    writer = FakeWriter([GOOD])
    assert repeat_reviews.verdict_of_percent_lines(writer) == "finished"
    assert "owe forty-six percent of" in writer.prompts[0]


def test_a_cut_percentage_is_sent_back_with_the_problem():
    writer = FakeWriter([CUT, GOOD])
    assert repeat_reviews.verdict_of_percent_lines(writer) == "finished"
    assert "leaves out a number" in writer.prompts[1]
    assert repeat_reviews.verdict_of_percent_lines(FakeWriter([CUT] * 3)) == "unfinished"


# The critic refuses digits, so the writer gets another try, as in a review.
def test_a_draft_with_digits_is_sent_back():
    writer = FakeWriter([repeat_reviews.PERCENT_LINES, GOOD])
    assert repeat_reviews.verdict_of_percent_lines(writer) == "finished"
    assert "has a digit" in writer.prompts[1]


def test_an_unusable_answer_is_one_unfinished_run(monkeypatch):
    def no_usable_answer(provider, state):
        raise ModelOutputError("no usable answer", 3)

    monkeypatch.setattr(repeat_reviews, "draft_of", no_usable_answer)
    assert repeat_reviews.verdict_of_percent_lines(None) == "unfinished"


def test_the_command_runs_only_with_a_real_model():
    chosen = run.choose_suites(["review_repeats", "--provider", "gemini"])
    assert chosen == ("gemini", ["review_repeats"])
    with pytest.raises(SystemExit):
        run.choose_suites(["review_repeats"])
