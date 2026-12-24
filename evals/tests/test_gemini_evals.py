# Spec 11e, R11: evals/run.py with --provider gemini. No Gemini call is ever made here:
# the suite functions are spies, the providers are only built (never asked), and the
# key is a made-up test value.

import pytest

import agent
import judge
import metrics
import multi_agent
import red_team
import run
from ai.providers import GeminiProvider
from real_model import is_real_model
from test_run_results import (  # noqa: F401  (world is a fixture)
    GATE_MOCK_ONLY,
    read_results,
    run_main,
    world,
)

TEST_KEY = "test-key-0123456789abcdefABCDEF"
SUITES = ["ask", "agent", "multi_agent", "red_team", "judge"]
SUITE_FUNCTIONS = {
    "ask": "run_ask",
    "agent": "run_agent_suite",
    "multi_agent": "run_multi_agent_suite",
    "red_team": "run_red_team",
    "judge": "run_judge_suite",
}


# Each test starts with an empty list of recorded metrics, as a new run does.
@pytest.fixture(autouse=True)
def fresh_metrics():
    metrics.recorded_metrics.clear()
    yield
    metrics.recorded_metrics.clear()


@pytest.fixture
def gemini_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", TEST_KEY)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_URL", "https://generativelanguage.googleapis.com")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")


# ---------- The command forms ----------


def test_eval_workers_start_with_the_mock(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    started = []

    class FakePopen:
        def __init__(self, command, cwd, env, stdout, stderr):
            started.append(env)

    monkeypatch.setattr(run.subprocess, "Popen", FakePopen)
    run.Worker("postgresql://made-up/db", "redis://127.0.0.1:6379/1", {}, tmp_path / "w.log")
    run.Worker("postgresql://made-up/db", "redis://127.0.0.1:6379/1",
               {"LLM_PROVIDER": "gemini"}, tmp_path / "w2.log")  # fmt: skip
    assert started[0]["LLM_PROVIDER"] == "mock"
    assert started[1]["LLM_PROVIDER"] == "gemini"


def test_gemini_is_a_real_model():
    assert is_real_model("gemini")
    assert is_real_model("ollama")
    assert not is_real_model("mock")


@pytest.mark.parametrize("suite", SUITES)
def test_a_suite_with_gemini_is_chosen(suite):
    assert run.choose_suites([suite, "--provider", "gemini"]) == ("gemini", [suite])


def test_explanations_with_gemini_is_chosen():
    assert run.choose_suites(["--provider", "gemini"]) == ("gemini", ["explanations"])


def test_gemini_with_gate_is_refused(world, monkeypatch, capsys):
    code, output = run_main(monkeypatch, capsys, ["ask", "--provider", "gemini", "--gate"])
    assert code == 2, output
    assert GATE_MOCK_ONLY in output
    assert world.suite_names() == []


def test_the_recorded_model_is_the_gemini_model(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    assert run.llm_model("gemini") == "gemini-3.1-flash-lite"


# ---------- The provider word reaches every suite ----------


def make_spy(world, suite: str, seen: dict):
    def fake_suite(provider: str = "mock"):
        world.calls.append(("suite", suite))
        seen["provider"] = provider
        return [True]

    return fake_suite


@pytest.mark.parametrize("suite", SUITES)
def test_each_suite_gets_the_provider_gemini(world, monkeypatch, capsys, suite):
    seen = {}
    monkeypatch.setattr(run, SUITE_FUNCTIONS[suite], make_spy(world, suite, seen))
    arguments = [suite, "--provider", "gemini", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert seen["provider"] == "gemini"
    assert read_results(world)["provider"] == "gemini"


def test_explanations_get_the_provider_gemini(world, monkeypatch, capsys):
    seen = {}

    def fake_real_model(provider: str) -> bool:
        seen["provider"] = provider
        return True

    monkeypatch.setattr(run, "run_real_model", fake_real_model)
    arguments = ["--provider", "gemini", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert seen["provider"] == "gemini"
    assert read_results(world)["provider"] == "gemini"


# A stand-in for running_api that keeps the settings it was given and starts nothing.
class NoApi(Exception):
    pass


def test_the_ask_api_runs_with_gemini(monkeypatch):
    given = []

    def fake_running_api(env, *arguments, **keywords):
        given.append(env)
        raise NoApi()

    monkeypatch.setattr(run, "running_api", fake_running_api)
    with pytest.raises(NoApi):
        run.run_ask("gemini")
    assert given == [{"LLM_PROVIDER": "gemini"}]


def test_the_explanations_api_runs_with_gemini(monkeypatch):
    given = []

    def fake_running_api(env, *arguments, **keywords):
        given.append(env)
        raise NoApi()

    monkeypatch.setattr(run, "running_api", fake_running_api)
    with pytest.raises(NoApi):
        run.run_real_model("gemini")
    assert given == [{"LLM_PROVIDER": "gemini"}]


def test_workers_run_with_gemini():
    assert agent.worker_env("gemini", "normal")["LLM_PROVIDER"] == "gemini"
    assert multi_agent.worker_env("gemini", "normal")["LLM_PROVIDER"] == "gemini"
    assert "LLM_MOCK_MODE" not in agent.worker_env("gemini", "normal")


def test_the_in_process_suites_build_gemini(gemini_key, monkeypatch):
    # Even with LLM_PROVIDER=mock in this process (run.py sets it), "gemini" is asked for.
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    for provider in [judge.make_provider("gemini"), red_team.make_provider("gemini")]:
        assert isinstance(provider, GeminiProvider)
        assert provider.model == "gemini-3.5-flash-lite"
        assert TEST_KEY not in repr(provider)
    # The setting is put back after the call.
    assert run.os.environ["LLM_PROVIDER"] == "mock"


def test_red_team_attacks_use_the_mode_gemini(monkeypatch):
    state = red_team.RedTeamState("gemini")
    red_team.catalogue_is_valid(None, state)
    modes = []

    def fake_attack(state, attack, mode):
        modes.append(mode)
        return red_team.AttackResult(attack["id"], mode, outcome="blocked", model_error=True)

    monkeypatch.setattr(red_team, "run_ask_attack", fake_attack)
    monkeypatch.setattr(red_team, "run_explanation_attack", fake_attack)
    red_team.ollama_attacks(None, state)
    assert len(modes) > 0
    for mode in modes:
        assert mode == "gemini"


def test_the_self_preference_study_is_skipped_for_gemini(gemini_key, monkeypatch, capsys):
    monkeypatch.setenv("JUDGE_SELF_PREFERENCE_MODELS", "llama3.2:3b, qwen2.5:3b")
    state = judge.JudgeState("gemini")
    judge.print_self_preference(state)
    assert "self-preference: not measured (Gemini run)" in capsys.readouterr().out


# ---------- A mock run stays mock with LLM_PROVIDER=gemini in the environment ----------


# These suites build their own mock providers; this test checks that they still do.
# That the process itself is set to the mock is checked by the no-key test below.
@pytest.mark.parametrize("suite_function", ["run_failover_suite", "run_cache_budget_suite"])
def test_a_mock_suite_never_calls_gemini(gemini_key, monkeypatch, suite_function):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    calls = []

    def no_gemini_call(self, *arguments, **keywords):
        calls.append(self.model)
        raise AssertionError("Gemini was called")

    monkeypatch.setattr(GeminiProvider, "complete", no_gemini_call)
    results = getattr(run, suite_function)()
    assert len(results) > 0
    assert all(results), results
    assert calls == []


# A .env that chooses Gemini without a key must not stop a mock suite either: the
# process's settings are read with LLM_PROVIDER=mock (run.use_run_prompts_in_this_process).
def test_a_mock_suite_runs_with_gemini_chosen_and_no_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    results = run.run_failover_suite()
    assert len(results) > 0
    assert all(results), results


# A real model gets the deadline set on the command line; a mock run always gets 60.
def test_a_real_model_gets_the_deadline_from_the_command_line(monkeypatch):
    # The app's own name (which .env may set) is ignored by the eval.
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "120")
    monkeypatch.setenv("EVAL_LLM_DEADLINE_SECONDS", "300")
    assert agent.worker_env("gemini", "normal")["LLM_DEADLINE_SECONDS"] == "300"
    assert agent.worker_env("mock", "normal")["LLM_DEADLINE_SECONDS"] == "60"
    assert agent.most_run_seconds("gemini") == 630
    assert agent.real_run_seconds() == 720
    # A mock run's check never loosens, whatever the environment says.
    assert agent.most_run_seconds("mock") == 390


def test_a_missing_or_odd_deadline_means_60(monkeypatch):
    for text in ["", "abc", "30", "601", "３００", "-5"]:
        monkeypatch.setenv("EVAL_LLM_DEADLINE_SECONDS", text)
        assert agent.worker_env("gemini", "normal")["LLM_DEADLINE_SECONDS"] == "60"
    monkeypatch.delenv("EVAL_LLM_DEADLINE_SECONDS")
    # A .env value of the app's own setting does not reach the eval's limits.
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "300")
    assert agent.worker_env("gemini", "normal")["LLM_DEADLINE_SECONDS"] == "60"
    assert agent.most_run_seconds("gemini") == 390
    assert agent.real_run_seconds() == 480
