# The repeated reviews (evals/repeat_reviews.py), without a real model or a database.

import json
from types import SimpleNamespace

import pytest

import repeat_reviews
import run
from ai.gateway import ModelOutputError, ModelQuotaUsedUpError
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
    assert repeat_reviews.verdict_of_a(memo_with(["The line is secured."])) == "incomplete"
    assert repeat_reviews.verdict_of_a(memo_with(["More than sixty days past due"])) == "finished"


# The amount and its currency were cut out, the "of" stayed (Gemini rerun, 2026-12-26).
@pytest.mark.parametrize(
    "text",
    ["Bank guarantees of were issued.", "A line of from the bank", "The bank gave guarantees of."],
)
def test_an_amount_cut_after_of_is_wrong(text):
    assert repeat_reviews.verdict_of_a(memo_with([text, "Past due"])) == "wrong"


@pytest.mark.parametrize("text", ["Bank guarantees were issued on behalf of the company.", "Rent is paid for by the owner."])
def test_a_whole_sentence_is_not_cut(text):
    assert not repeat_reviews.has_cut_number([text])


def test_incomplete_memos_are_counted_but_not_wrong(capsys):
    repeat_reviews.check_verdicts("A", ["finished"] * 4 + ["incomplete"])
    assert "0 wrong, 1 incomplete" in capsys.readouterr().out
    with pytest.raises(AssertionError, match="only 3 of 5 finished"):
        repeat_reviews.check_verdicts("A", ["finished"] * 3 + ["incomplete"] * 2)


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
    # Ollama's repeats would be copies.
    with pytest.raises(SystemExit):
        run.choose_suites(["review_repeats", "--provider", "ollama"])


# ---------- A seed for each repeat, and the daily quota ----------


def test_each_repeat_has_its_own_seeds():
    used = []
    for number in range(1, repeat_reviews.MOST_REPEATS + 1):
        seed = repeat_reviews.seed_of(number)
        used = used + [seed, seed + 2, seed + 3]
    assert used[0] == 42
    assert len(set(used)) == len(used)


class FakeWorker:
    def __init__(self, env: dict):
        self.env = env
        self.stopped = False

    def log(self) -> str:
        return ""

    def stop(self) -> None:
        self.stopped = True


# A state whose workers are fakes; `workers` lists every worker that was started.
def state_with_workers(workers: list):
    state = repeat_reviews.MultiAgentState("gemini")

    def make_worker(env: dict, log_name: str) -> FakeWorker:
        # Two workers at once could both take the review.
        assert workers[-1].stopped
        workers.append(FakeWorker(env))
        return workers[-1]

    workers.append(FakeWorker({}))
    state.make_worker = make_worker
    state.use_worker(workers[0])
    return state


def finished_record() -> dict:
    return {"memo": memo_with(["More than sixty days past due"]), "run": {"agents": [], "stop_reason": "completed"}}


def quota_record() -> dict:
    agents = [{"agent": "risk_analyst", "stop_reason": "model_quota"}]
    return {"memo": None, "run": {"agents": agents, "stop_reason": "agent_stopped"}}


# review_and_record answers with these records in order.
def fake_reviews(monkeypatch, records: list) -> None:
    def next_record(api, state, label, case_key):
        return records.pop(0)

    monkeypatch.setattr(repeat_reviews.multi_agent, "review_and_record", next_record)


def test_each_review_runs_in_a_worker_with_its_own_seed(monkeypatch):
    monkeypatch.setenv("EVAL_REVIEW_REPEATS", "3")
    workers = []
    state = state_with_workers(workers)
    fake_reviews(monkeypatch, [finished_record(), finished_record(), finished_record()])
    repeat_reviews.repeated_reviews(None, state, "A", repeat_reviews.verdict_of_a)
    seeds = []
    for worker in workers[1:]:
        seeds.append(worker.env["EVAL_GEMINI_SEED"])
    assert seeds == ["42", "142", "242"]


def test_a_used_up_quota_stops_the_repeats_and_the_later_rows(monkeypatch, capsys):
    monkeypatch.setenv("EVAL_REVIEW_REPEATS", "5")
    state = state_with_workers([])
    records = [finished_record(), finished_record(), quota_record(), finished_record()]
    fake_reviews(monkeypatch, records)
    with pytest.raises(AssertionError, match="NOT RUN: 3 of 5 repeats"):
        repeat_reviews.repeated_reviews(None, state, "A", repeat_reviews.verdict_of_a)
    assert "seed 142: finished" in capsys.readouterr().out
    # The next row starts no review at all.
    with pytest.raises(AssertionError, match="NOT RUN: case N"):
        repeat_reviews.repeated_reviews(None, state, "N", repeat_reviews.verdict_of_n)
    assert len(records) == 1


def test_a_wrong_memo_before_the_quota_still_counts(monkeypatch):
    monkeypatch.setenv("EVAL_REVIEW_REPEATS", "5")
    state = state_with_workers([])
    wrong = finished_record()
    wrong["memo"] = memo_with([NO_RISKS_TEXT])
    fake_reviews(monkeypatch, [wrong, quota_record()])
    with pytest.raises(AssertionError, match="1 wrong memos"):
        repeat_reviews.repeated_reviews(None, state, "A", repeat_reviews.verdict_of_a)


def test_the_percent_lines_use_the_seeds_and_stop_at_the_quota(monkeypatch):
    monkeypatch.setenv("EVAL_REVIEW_REPEATS", "3")
    monkeypatch.setenv("EVAL_GEMINI_SEED", "")
    seeds = []

    def fake_provider(name):
        seeds.append(run.os.environ["EVAL_GEMINI_SEED"])
        return None

    def fake_verdict(provider):
        if len(seeds) == 2:
            raise ModelQuotaUsedUpError("used up")
        return "finished"

    monkeypatch.setattr(repeat_reviews, "real_model_provider", fake_provider)
    monkeypatch.setattr(repeat_reviews, "verdict_of_percent_lines", fake_verdict)
    state = SimpleNamespace(provider="gemini")
    with pytest.raises(AssertionError, match="NOT RUN: 2 of 3 repeats"):
        repeat_reviews.percent_lines(None, state)
    assert seeds == ["42", "142"]
    assert run.os.environ["EVAL_GEMINI_SEED"] == ""
