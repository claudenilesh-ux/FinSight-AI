# Tests of the reranker choice in evals/run.py and the RR1 and RR2 checks in
# evals/retrieval.py (spec 06b). No API, worker, database or network is started.

import sys

import pytest

import retrieval
import run


@pytest.fixture(autouse=True)
def default_choices(monkeypatch):
    # monkeypatch puts the module's own values back after each test.
    monkeypatch.setattr(run, "reranker_choice", "none")
    monkeypatch.setattr(run, "embedding_choice", "mock")


# ---------- --reranker ----------


def test_no_reranker_option_means_none():
    rest = run.read_reranker_choice(["retrieval", "--no-record"])
    assert rest == ["retrieval", "--no-record"]
    assert run.reranker_choice == "none"


@pytest.mark.parametrize("value", ["none", "lexical", "cross_encoder"])
def test_each_reranker_is_taken_out_and_remembered(value):
    rest = run.read_reranker_choice(["retrieval", "--reranker", value, "--no-record"])
    assert rest == ["retrieval", "--no-record"]
    assert run.reranker_choice == value


def test_a_second_run_starts_again_from_none():
    run.read_reranker_choice(["--reranker", "lexical"])
    run.read_reranker_choice(["retrieval"])
    assert run.reranker_choice == "none"


@pytest.mark.parametrize(
    "arguments",
    [
        ["retrieval", "--reranker"],
        ["retrieval", "--reranker", "cohere"],
        ["retrieval", "--reranker", "Lexical"],
        ["retrieval", "--reranker", ""],
        ["--reranker", "--no-record"],
    ],
)
def test_a_wrong_reranker_stops_the_run(arguments):
    with pytest.raises(SystemExit) as stopped:
        run.read_reranker_choice(arguments)
    assert "--reranker lexical" in str(stopped.value)


def test_the_gate_refuses_a_run_with_a_reranker(monkeypatch, capsys):
    arguments = ["run.py", "retrieval", "--reranker", "lexical", "--gate", "--no-record"]
    monkeypatch.setattr(sys, "argv", arguments)

    # Nothing may run: the gate check comes before any suite.
    def must_not_run(provider, suites):
        raise AssertionError("a suite ran")

    monkeypatch.setattr(run, "run_chosen", must_not_run)
    with pytest.raises(SystemExit) as stopped:
        run.main()
    assert stopped.value.code == 2
    assert run.GATE_NO_RERANKER in capsys.readouterr().out


# ---------- set_server_env ----------


def test_server_env_sets_every_reranker_key_over_dotenv_values():
    # Values as a .env file could give them; each must be replaced.
    env = {
        "RERANKER": "cross_encoder",
        "RERANKER_MODEL": "someone/other-model",
        "RERANK_CANDIDATES": "99",
        "RERANK_TIMEOUT_SECONDS": "0.5",
        "RERANKER_CACHE_FOLDER": "/somewhere/else",
    }
    run.set_server_env(env)
    assert env["RERANKER"] == "none"
    assert env["RERANKER_MODEL"] == ""
    assert env["RERANK_CANDIDATES"] == "20"
    assert env["RERANK_TIMEOUT_SECONDS"] == "10"
    expected_folder = run.EVALS.resolve().parent / ".cache" / "reranker"
    assert env["RERANKER_CACHE_FOLDER"] == str(expected_folder)


def test_server_env_sets_the_keys_when_missing():
    # Set, never left out: load_dotenv would fill a missing key from .env (mistakes.md).
    env = {}
    run.set_server_env(env)
    for key in (
        "RERANKER",
        "RERANKER_MODEL",
        "RERANK_CANDIDATES",
        "RERANK_TIMEOUT_SECONDS",
        "RERANKER_CACHE_FOLDER",
    ):
        assert key in env, key


def test_server_env_uses_the_chosen_reranker():
    run.read_reranker_choice(["retrieval", "--reranker", "cross_encoder"])
    env = {}
    run.set_server_env(env)
    assert env["RERANKER"] == "cross_encoder"


def test_the_cache_folder_is_an_absolute_path():
    assert run.RERANKER_CACHE_FOLDER.is_absolute()


# ---------- The checks of RR1 and RR2 ----------


def result(chunk_id: str, rerank_score) -> dict:
    return {"chunk_id": chunk_id, "rerank_score": rerank_score}


def answer(reranker: str, failed, results: list[dict]) -> dict:
    return {"reranker": reranker, "reranker_failed": failed, "results": results}


def test_state_keeps_the_main_reranker():
    state = retrieval.RetrievalState("mock-hash-v1", "none", "lexical")
    assert state.reranker == "lexical"
    assert retrieval.RetrievalState("mock-hash-v1", "none").reranker == "none"


def test_a_good_lexical_answer_has_no_problems():
    good = answer("lexical", False, [result("a", 0.4), result("b", 0.0)])
    assert retrieval.lexical_answer_problems(good) == []


def test_lexical_problems_name_each_fault():
    assert retrieval.lexical_answer_problems(answer("none", False, []))
    assert retrieval.lexical_answer_problems(answer("lexical", True, []))
    # The backend before spec 06b: no reranker_failed and no rerank_score at all.
    old = {"reranker": "lexical", "results": [{"chunk_id": "a"}]}
    assert len(retrieval.lexical_answer_problems(old)) == 2
    assert retrieval.lexical_answer_problems(answer("lexical", False, [result("a", None)]))


def test_a_good_failed_answer_has_no_problems():
    failed = answer("cross_encoder", True, [result("a", None), result("b", None)])
    assert retrieval.failed_answer_problems(failed, ["a", "b"]) == []


def test_failed_problems_name_each_fault():
    results = [result("a", None), result("b", None)]
    assert retrieval.failed_answer_problems(answer("none", True, results), ["a", "b"])
    assert retrieval.failed_answer_problems(answer("cross_encoder", False, results), ["a", "b"])
    scored = [result("a", 0.5), result("b", None)]
    assert retrieval.failed_answer_problems(answer("cross_encoder", True, scored), ["a", "b"])
    # Another order than the main API's.
    assert retrieval.failed_answer_problems(answer("cross_encoder", True, results), ["b", "a"])


def test_no_main_order_skips_only_the_order_check():
    results = [result("b", None), result("a", None)]
    assert retrieval.failed_answer_problems(answer("cross_encoder", True, results), None) == []


GOOD_LOG = """INFO: ai.gateway: rerank call: provider=cross_encoder model=m inputs=5 tokens_in=0 latency_ms=3 cost=0 case_id=c trace_id=t result=failed detail=ValueError
WARNING: ai.search: reranking failed (ModelUnavailableError); the hybrid order is kept
INFO: ai.gateway: rerank call: provider=cross_encoder model=m inputs=5 tokens_in=0 latency_ms=2 cost=0 case_id=c trace_id=t result=failed detail=ValueError
WARNING: ai.search: reranking failed (ModelUnavailableError); the hybrid order is kept
"""
QUESTIONS = ["Which bank provides the facility?", "What is the loan term?"]


def test_a_good_failed_reranker_log_has_no_problems():
    assert retrieval.failed_reranker_log_problems(GOOD_LOG, QUESTIONS) == []


def test_the_log_check_needs_one_call_line_and_one_warning_per_search():
    one_search = "\n".join(GOOD_LOG.splitlines()[:2])
    problems = retrieval.failed_reranker_log_problems(one_search, QUESTIONS)
    assert len(problems) == 2


def test_the_log_check_refuses_a_call_that_did_not_fail():
    log = GOOD_LOG.replace("result=failed", "result=ok", 1)
    assert retrieval.failed_reranker_log_problems(log, QUESTIONS)


def test_the_log_check_refuses_a_warning_without_the_error_type():
    log = GOOD_LOG.replace("(ModelUnavailableError)", "(the model is missing)", 1)
    assert retrieval.failed_reranker_log_problems(log, QUESTIONS)


def test_the_log_check_refuses_question_text():
    log = GOOD_LOG + f"WARNING: ai.other: {QUESTIONS[1]}\n"
    assert retrieval.failed_reranker_log_problems(log, QUESTIONS)


def test_chunk_ids_keep_the_order():
    assert retrieval.chunk_ids(answer("none", False, [result("b", None), result("a", None)])) == [
        "b",
        "a",
    ]


def test_rr1_and_rr2_sit_after_the_golden_set_and_before_the_delete():
    names = []
    for row in retrieval.MAIN_ROWS:
        names.append(row.__name__)
    golden = names.index("golden_set_scores")
    assert names[golden + 1] == "lexical_reranker_scores"
    assert names[golden + 2] == "missing_reranker_model_keeps_the_order"
    assert names.index("deleted_notes_are_not_searched") > golden + 2
