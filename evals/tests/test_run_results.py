# Tests of the end of an eval run in evals/run.py (spec 09a, R3 to R6, R11 and R12).
#
# These tests never start an API, a worker or a database:
#   - the suite functions of run.py are replaced by fakes that return made-up results,
#   - run.is_at_head and run.record_eval_run are replaced by fakes that only remember
#     how they were called (run.py imports both by name from database/eval_history.py),
#   - DATABASE_URL is a made-up address with a made-up password, so a test can check
#     that the address never reaches the output or the results file.
# The gate is the real evals/gate.py, run on a small baseline file written here.
#
# Only the R12 tests start a real Python process: the backend's own ai.prompts module,
# with the environment that run.py builds for its APIs and workers.

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

import metrics
import run

PROJECT = Path(run.__file__).resolve().parent.parent
BACKEND = PROJECT / "backend"
DEFAULT_PROMPTS = BACKEND / "ai" / "prompts"
WORSE_PROMPT = PROJECT / "evals" / "worse_prompts" / "explain_ratio.v900.md"

FAKE_PASSWORD = "secret-password-123"
FAKE_URL = f"postgresql://nobody:{FAKE_PASSWORD}@127.0.0.1:1/never_used"

ALL_SUITES = [
    "correctness", "edge_cases", "end_to_end", "jobs", "explanations", "retrieval", "ask",
    "agent", "multi_agent", "failover", "cache_budget", "observability", "tracing", "mcp", "red_team",
    "judge",
]  # fmt: skip

RUN_KEYS = {
    "format", "started_at", "finished_at", "duration_seconds", "git_commit", "git_dirty",
    "provider", "llm_model", "embedding_model", "prompt_versions", "prompts_folder_default",
    "suites", "full_run", "suite_seconds", "rows_passed", "rows_total", "passed", "metrics",
}  # fmt: skip

METRIC_KEYS = {"suite", "metric", "value", "detail", "pass_mark", "higher_is_better"}

GATE_MOCK_ONLY = "The gate compares mock runs only."
NOT_AT_HEAD = (
    "The app database is not at the newest migration. "
    "Run `alembic upgrade head` in backend/ first, or add --no-record."
)


# ---------- The fake world: suites, database check and record ----------


class FakeWorld:
    def __init__(self):
        # Everything that happened, in order: ("suite", name), ("is_at_head",), ("record",).
        self.calls = []
        # What each fake suite returns (default: two rows that passed).
        self.results = {}
        # An error a fake suite raises instead of returning.
        self.errors = {}
        self.at_head = True
        self.at_head_error = None
        self.record_error = None
        # The arguments of every record_eval_run call.
        self.records = []
        # The results file path the run was given, to check it exists when recording.
        self.results_path = None
        # Something the explanations fake does while it "runs", such as starting a server.
        self.during_explanations = None

    def suite_names(self) -> list[str]:
        names = []
        for call in self.calls:
            if call[0] == "suite":
                names.append(call[1])
        return names

    def count(self, kind: str) -> int:
        number = 0
        for call in self.calls:
            if call[0] == kind:
                number += 1
        return number


# One fake suite function. It accepts any arguments, as the real ones differ.
def make_fake_suite(world: FakeWorld, name: str):
    def fake_suite(*arguments, **keywords):
        world.calls.append(("suite", name))
        if name in world.errors:
            raise world.errors[name]
        if name == "explanations":
            # The real suite records its named scores from inside its rows.
            metrics.record(metrics.share("explanations", "explanations_ok", 7, 7, pass_mark=1.0))
            metrics.record(metrics.count("explanations", "explanations_withheld", 0, pass_mark=0))
            if world.during_explanations is not None:
                world.during_explanations()
        return world.results.get(name, [True, True])

    return fake_suite


@contextmanager
def fake_running_api(*arguments, **keywords):
    yield None


@pytest.fixture
def world(monkeypatch, tmp_path):
    world = FakeWorld()
    world.results_path = tmp_path / "results.json"

    monkeypatch.setenv("DATABASE_URL", FAKE_URL)
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", "")

    # The suites of run_suites(); the three JSON-style suites share running_api.
    monkeypatch.setattr(run, "run_job_stories", make_fake_suite(world, "jobs"))
    monkeypatch.setattr(run, "run_explanations", make_fake_suite(world, "explanations"))
    monkeypatch.setattr(run, "run_retrieval", make_fake_suite(world, "retrieval"))
    monkeypatch.setattr(run, "run_ask", make_fake_suite(world, "ask"))
    monkeypatch.setattr(run, "run_agent_suite", make_fake_suite(world, "agent"))
    monkeypatch.setattr(run, "run_multi_agent_suite", make_fake_suite(world, "multi_agent"))
    # The red-team suite starts its own APIs and workers (spec 10a, R11).
    monkeypatch.setattr(run, "run_failover_suite", make_fake_suite(world, "failover"))
    monkeypatch.setattr(run, "run_cache_budget_suite", make_fake_suite(world, "cache_budget"))
    monkeypatch.setattr(run, "run_observability_suite", make_fake_suite(world, "observability"))
    monkeypatch.setattr(run, "run_tracing_suite", make_fake_suite(world, "tracing"))
    monkeypatch.setattr(run, "run_mcp_suite", make_fake_suite(world, "mcp"))
    monkeypatch.setattr(run, "run_red_team", make_fake_suite(world, "red_team"))
    # The judge suite runs in-process (spec 09b, R16).
    monkeypatch.setattr(run, "run_judge_suite", make_fake_suite(world, "judge"))
    monkeypatch.setattr(run, "run_stories", make_fake_suite(world, "end_to_end"))

    def fake_json_suite(api, suite):
        return make_fake_suite(world, suite)()

    monkeypatch.setattr(run, "run_json_suite", fake_json_suite)

    def fake_is_at_head(database_url):
        world.calls.append(("is_at_head", database_url))
        if world.at_head_error is not None:
            raise world.at_head_error
        return world.at_head

    def fake_record_eval_run(database_url, results, gate_result):
        world.calls.append(("record",))
        # The results file is written before recording (R4), with the same content.
        assert world.results_path.exists(), "the results file was not written before recording"
        assert json.loads(world.results_path.read_text()) == results
        world.records.append(
            {"database_url": database_url, "results": results, "gate_result": gate_result}
        )
        # A marker in the output, to check the gate report is printed after recording.
        print("<<recorded>>")
        if world.record_error is not None:
            raise world.record_error
        return uuid.uuid4()

    monkeypatch.setattr(run, "is_at_head", fake_is_at_head)
    monkeypatch.setattr(run, "record_eval_run", fake_record_eval_run)

    # A stale metric from "an earlier run": run.py must clear it at the start.
    metrics.clear()
    metrics.record(metrics.count("ask", "stale_metric", 9))
    yield world
    metrics.clear()


# Run run.py's main() with these arguments. Returns (exit code, everything printed).
def run_main(monkeypatch, capsys, arguments: list[str]) -> tuple[int, str]:
    monkeypatch.setattr(sys, "argv", ["run.py", *arguments])
    code = 0
    message = ""
    try:
        run.main()
    except SystemExit as stop:
        if stop.code is None:
            code = 0
        elif isinstance(stop.code, int):
            code = stop.code
        else:
            # SystemExit("text") exits with 1 and prints the text.
            code = 1
            message = str(stop.code)
    captured = capsys.readouterr()
    return code, captured.out + captured.err + message


def read_results(world: FakeWorld) -> dict:
    return json.loads(world.results_path.read_text())


def find_metric(results: dict, suite: str, name: str) -> dict | None:
    for item in results["metrics"]:
        if item["suite"] == suite and item["metric"] == name:
            return item
    return None


# The metrics of a fake "explanations" run with two passed rows, as a baseline file.
def write_baseline(path: Path, rows_total: float = 2.0) -> str:
    baseline = {
        "format": 1,
        "git_commit": None,
        "provider": "mock",
        "llm_model": "mock",
        "embedding_model": "mock-hash-v1",
        "prompt_versions": {"explain_ratio": 1},
        "metrics": [
            {"suite": "explanations", "metric": "explanations_ok", "value": 1.0,
             "detail": "7 of 7", "pass_mark": 1.0, "higher_is_better": True},
            {"suite": "explanations", "metric": "explanations_withheld", "value": 0.0,
             "detail": "0", "pass_mark": 0.0, "higher_is_better": False},
            {"suite": "explanations", "metric": "rows_passed", "value": 1.0,
             "detail": "2 of 2", "pass_mark": 1.0, "higher_is_better": True},
            {"suite": "explanations", "metric": "rows_total", "value": rows_total,
             "detail": "2", "pass_mark": None, "higher_is_better": True},
        ],
        "accepted_drops": [],
    }  # fmt: skip
    path.write_text(json.dumps(baseline))
    return str(path)


# The highest version of every prompt file in a folder, worked out here, not by the app.
def prompt_versions_in(folder: Path) -> dict:
    versions = {}
    for path in folder.iterdir():
        match = re.match(r"^([a-z0-9_]+)\.v(\d+)\.md$", path.name)
        if match is None:
            continue
        name = match.group(1)
        version = int(match.group(2))
        if version > versions.get(name, 0):
            versions[name] = version
    return versions


# A copy of the default prompts plus the worse explain_ratio v900, as the proof makes it.
def make_proof_folder(folder: Path) -> Path:
    folder.mkdir()
    for path in DEFAULT_PROMPTS.glob("*.md"):
        shutil.copy(path, folder / path.name)
    shutil.copy(WORSE_PROMPT, folder / WORSE_PROMPT.name)
    return folder


# A folder with only a fake explain_ratio v7, standing for a .env value of LLM_PROMPTS_FOLDER.
def make_env_folder(folder: Path) -> Path:
    folder.mkdir()
    text = DEFAULT_PROMPTS.joinpath("explain_ratio.v1.md").read_text()
    text = text.replace("# explain_ratio v1\n", "# explain_ratio v7\n", 1)
    (folder / "explain_ratio.v7.md").write_text(text)
    return folder


# ---------- R4: the results file ----------


def test_results_file_has_exactly_the_contract_keys(world, monkeypatch, capsys):
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output

    text = world.results_path.read_text()
    results = json.loads(text)
    assert set(results) == RUN_KEYS
    for item in results["metrics"]:
        assert set(item) == METRIC_KEYS
    # No database address and no password in the file.
    assert "postgresql://" not in text
    assert FAKE_PASSWORD not in text

    assert results["format"] == 1
    assert results["provider"] == "mock"
    assert results["llm_model"] == "mock"
    assert results["embedding_model"] == "mock-hash-v1"
    assert results["suites"] == ["explanations"]
    assert results["full_run"] is False
    assert results["passed"] is True
    assert results["rows_passed"] == 2
    assert results["rows_total"] == 2
    assert list(results["suite_seconds"]) == ["explanations"]
    assert results["duration_seconds"] >= 0


def test_results_file_holds_rows_metrics_and_suite_scores(world, monkeypatch, capsys):
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    results = read_results(world)

    rows_passed = find_metric(results, "explanations", "rows_passed")
    assert rows_passed is not None
    assert rows_passed["value"] == 1.0
    assert rows_passed["detail"] == "2 of 2"
    assert rows_passed["pass_mark"] == 1.0
    assert rows_passed["higher_is_better"] is True

    rows_total = find_metric(results, "explanations", "rows_total")
    assert rows_total is not None
    assert rows_total["value"] == 2.0
    assert rows_total["pass_mark"] is None
    assert rows_total["higher_is_better"] is True

    assert find_metric(results, "explanations", "explanations_ok")["value"] == 1.0
    # metrics.clear() ran at the start: the stale metric is gone.
    assert find_metric(results, "ask", "stale_metric") is None


def test_results_file_written_when_rows_fail(world, monkeypatch, capsys):
    world.results["explanations"] = [True, False]
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output

    results = read_results(world)
    assert results["passed"] is False
    assert results["rows_passed"] == 1
    assert results["rows_total"] == 2
    rows_passed = find_metric(results, "explanations", "rows_passed")
    assert rows_passed["value"] == 0.5
    assert rows_passed["detail"] == "1 of 2"


def test_results_file_default_path(world, monkeypatch, capsys):
    default_path = Path(os.environ.get("TMPDIR", "/tmp")) / "finsight-eval-workers"
    default_path = default_path / "eval-results.json"
    started = time.time()
    code, output = run_main(monkeypatch, capsys, ["explanations", "--no-record"])
    assert code == 0, output
    assert default_path.exists()
    # Written by this run, not left over from an earlier one.
    assert default_path.stat().st_mtime >= started - 1
    assert json.loads(default_path.read_text())["suites"] == ["explanations"]


def test_full_run_holds_every_suite(world, monkeypatch, capsys):
    monkeypatch.setattr(run, "running_api", fake_running_api)
    code, output = run_main(monkeypatch, capsys, ["--no-record", "--results", str(world.results_path)])
    assert code == 0, output

    results = read_results(world)
    assert results["full_run"] is True
    assert sorted(results["suites"]) == sorted(ALL_SUITES)
    assert sorted(world.suite_names()) == sorted(ALL_SUITES)
    # rows_passed and rows_total for each of the ten suites.
    for suite in ALL_SUITES:
        assert find_metric(results, suite, "rows_passed") is not None, suite
        assert find_metric(results, suite, "rows_total") is not None, suite
    assert results["rows_total"] == 2 * len(ALL_SUITES)


# ---------- R5: prompt versions and git ----------


def test_prompt_versions_of_the_default_folder(world, monkeypatch, capsys):
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output

    results = read_results(world)
    assert results["prompt_versions"] == prompt_versions_in(DEFAULT_PROMPTS)
    assert results["prompt_versions"]["explain_ratio"] == 1
    assert results["prompts_folder_default"] is True


def test_prompt_versions_ignore_the_environment(world, monkeypatch, capsys, tmp_path):
    # A .env value of LLM_PROMPTS_FOLDER, loaded into run.py's own environment,
    # never changes what the run records (R5).
    env_folder = make_env_folder(tmp_path / "env-prompts")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(env_folder))
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output

    results = read_results(world)
    assert results["prompt_versions"]["explain_ratio"] == 1
    assert results["prompts_folder_default"] is True


def test_prompts_folder_option(world, monkeypatch, capsys, tmp_path):
    proof_folder = make_proof_folder(tmp_path / "proof-prompts")
    arguments = [
        "explanations", "--no-record", "--results", str(world.results_path),
        "--prompts-folder", str(proof_folder),
    ]  # fmt: skip
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output

    results = read_results(world)
    assert results["prompt_versions"]["explain_ratio"] == 900
    assert results["prompt_versions"]["agent_step"] == prompt_versions_in(DEFAULT_PROMPTS)["agent_step"]
    assert results["prompts_folder_default"] is False


def test_prompts_folder_option_relative_path_is_made_absolute(world, monkeypatch, capsys, tmp_path):
    make_proof_folder(tmp_path / "proof-prompts")
    monkeypatch.chdir(tmp_path)
    arguments = [
        "explanations", "--no-record", "--results", str(world.results_path),
        "--prompts-folder", "proof-prompts",
    ]  # fmt: skip
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert read_results(world)["prompt_versions"]["explain_ratio"] == 900


def test_prompts_folder_option_missing_folder_is_refused(world, monkeypatch, capsys, tmp_path):
    arguments = [
        "explanations", "--no-record", "--results", str(world.results_path),
        "--prompts-folder", str(tmp_path / "no-such-folder"),
    ]  # fmt: skip
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 2, output
    assert world.suite_names() == []
    assert not world.results_path.exists()


def test_git_commit_and_dirty(world, monkeypatch, capsys):
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    results = read_results(world)

    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT, capture_output=True, text=True
    )
    if head.returncode == 0:
        assert results["git_commit"] == head.stdout.strip()
        assert re.fullmatch(r"[0-9a-f]{40}", results["git_commit"])
        assert isinstance(results["git_dirty"], bool)
    else:
        assert results["git_commit"] is None
        assert results["git_dirty"] is None


# ---------- R3: a suite that errors, and prepare_database's SystemExit ----------


def test_suite_error_is_recorded_and_the_next_suite_runs(world, monkeypatch, capsys):
    world.errors["explanations"] = RuntimeError("The API stopped while starting.")
    arguments = ["explanations", "retrieval", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    assert "RuntimeError" in output
    # The next suite still ran.
    assert world.suite_names() == ["explanations", "retrieval"]

    results = read_results(world)
    assert results["passed"] is False
    rows_passed = find_metric(results, "explanations", "rows_passed")
    assert rows_passed["value"] == 0.0
    assert rows_passed["detail"] == "0 of 0"
    assert find_metric(results, "explanations", "rows_total")["value"] == 0.0
    assert find_metric(results, "retrieval", "rows_passed")["value"] == 1.0

    # Recorded once, with passed false.
    assert len(world.records) == 1
    assert world.records[0]["results"]["passed"] is False


def test_prepare_database_system_exit_stops_the_whole_run(world, monkeypatch, capsys):
    def in_use(name):
        raise SystemExit(f"{name} is in use. Stop the other eval run first.")

    monkeypatch.setattr(run, "prepare_database", in_use)
    arguments = ["correctness", "explanations", "--gate", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    assert "is in use" in output
    # Nothing written, no gate, no record, and no later suite.
    assert not world.results_path.exists()
    assert world.count("record") == 0
    assert "explanations" not in world.suite_names()
    assert "Gate:" not in output


def test_system_exit_inside_a_suite_stops_the_whole_run(world, monkeypatch, capsys):
    # run_explanations calls running_api, which calls prepare_database.
    world.errors["explanations"] = SystemExit("finsight_eval is in use. Stop the other eval run first.")
    arguments = ["explanations", "retrieval", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    assert not world.results_path.exists()
    assert world.count("record") == 0
    assert world.suite_names() == ["explanations"]


# ---------- R6: recording ----------


def test_run_is_recorded_once_without_gate(world, monkeypatch, capsys):
    arguments = ["explanations", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output

    assert len(world.records) == 1
    record = world.records[0]
    assert record["database_url"] == FAKE_URL
    assert record["gate_result"] is None
    assert record["results"] == read_results(world)
    # The database check runs before the first suite.
    kinds = []
    for call in world.calls:
        kinds.append(call[0])
    assert kinds.index("is_at_head") < kinds.index("suite")
    assert kinds[-1] == "record"
    assert FAKE_PASSWORD not in output


def test_no_record_skips_check_and_write(world, monkeypatch, capsys):
    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert "Not recorded (--no-record)." in output
    assert world.count("is_at_head") == 0
    assert world.count("record") == 0


def test_database_not_at_head_stops_before_the_first_suite(world, monkeypatch, capsys):
    world.at_head = False
    arguments = ["explanations", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code != 0, output
    assert NOT_AT_HEAD in output
    assert world.suite_names() == []
    assert world.count("record") == 0


def test_unreachable_database_stops_before_the_first_suite(world, monkeypatch, capsys):
    world.at_head_error = ConnectionError(f"could not connect to {FAKE_URL}")
    arguments = ["explanations", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code != 0, output
    assert world.suite_names() == []
    assert world.count("record") == 0
    # The address holds a password: it is never printed.
    assert FAKE_PASSWORD not in output


def test_failed_record_prints_only_the_error_type(world, monkeypatch, capsys):
    world.record_error = ConnectionError(f"could not connect to {FAKE_URL}")
    arguments = ["explanations", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    assert "NOT RECORDED: ConnectionError" in output
    assert FAKE_PASSWORD not in output
    assert "postgresql://" not in output


# ---------- R11: --gate ----------


def test_gate_pass_order_and_result(world, monkeypatch, capsys, tmp_path):
    baseline = write_baseline(tmp_path / "baseline.json")
    arguments = ["explanations", "--gate", "--baseline", baseline, "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output

    assert len(world.records) == 1
    # The gate ran before recording, so the record carries its result.
    assert world.records[0]["gate_result"] == "pass"
    # The report and the verdict are printed after recording.
    assert output.index("<<recorded>>") < output.index("Eval gate:")
    assert output.index("Eval gate:") < output.index("Gate: PASS (4 metrics compared)")
    # The baseline holds only the explanations suite, so no suite is left out.
    assert "not compared" not in output


def test_gate_fail_exits_1(world, monkeypatch, capsys, tmp_path):
    # The baseline has 3 rows; this run has 2: a row was removed.
    baseline = write_baseline(tmp_path / "baseline.json", rows_total=3.0)
    arguments = ["explanations", "--gate", "--baseline", baseline, "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    assert world.records[0]["gate_result"] == "fail"
    assert "FAIL  explanations/rows_total: 3.0000 -> 2.0000 (allowed: >= 3.0000)" in output
    assert "Gate: FAIL (1 problem" in output


def test_gate_runs_when_rows_failed(world, monkeypatch, capsys, tmp_path):
    world.results["explanations"] = [True, False]
    baseline = write_baseline(tmp_path / "baseline.json")
    arguments = ["explanations", "--gate", "--baseline", baseline, "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    # The report still shows the scores.
    assert "FAIL  explanations/rows_passed: 1.0000 -> 0.5000 (allowed: >= 1.0000)" in output
    assert world.records[0]["gate_result"] == "fail"


def test_gate_error_exits_2_and_is_recorded(world, monkeypatch, capsys, tmp_path):
    missing = str(tmp_path / "no-baseline.json")
    arguments = ["explanations", "--gate", "--baseline", missing, "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 2, output
    assert len(world.records) == 1
    assert world.records[0]["gate_result"] == "error"


def test_gate_with_failed_record_prints_not_recorded_before_the_verdict(
    world, monkeypatch, capsys, tmp_path
):
    world.record_error = ConnectionError(f"could not connect to {FAKE_URL}")
    baseline = write_baseline(tmp_path / "baseline.json")
    arguments = ["explanations", "--gate", "--baseline", baseline, "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 1, output
    assert output.index("NOT RECORDED: ConnectionError") < output.index("Gate: PASS")
    assert FAKE_PASSWORD not in output


def test_gate_with_no_record(world, monkeypatch, capsys, tmp_path):
    baseline = write_baseline(tmp_path / "baseline.json")
    arguments = [
        "explanations", "--gate", "--no-record", "--baseline", baseline,
        "--results", str(world.results_path),
    ]  # fmt: skip
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert world.count("record") == 0
    assert "Not recorded (--no-record)." in output
    assert "Gate: PASS" in output


def test_gate_with_ollama_provider_is_refused_at_the_start(world, monkeypatch, capsys):
    code, output = run_main(monkeypatch, capsys, ["--gate", "--provider", "ollama"])
    assert code == 2, output
    assert GATE_MOCK_ONLY in output
    assert world.suite_names() == []
    assert world.count("is_at_head") == 0


def test_gate_with_ollama_embedding_is_refused_at_the_start(world, monkeypatch, capsys):
    code, output = run_main(monkeypatch, capsys, ["retrieval", "--embedding", "ollama", "--gate"])
    assert code == 2, output
    assert GATE_MOCK_ONLY in output
    assert world.suite_names() == []
    assert world.count("is_at_head") == 0


# ---------- R12: the environment of every API and worker run.py starts ----------


class FakeProcess:
    returncode = 0

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


# Replace subprocess.Popen while run.py runs: servers and workers are not started, only
# their environments kept; any other command (such as git) runs for real.
@contextmanager
def capture_started_environments(monkeypatch):
    real_popen = subprocess.Popen
    environments = []

    def fake_popen(command, *arguments, **keywords):
        if isinstance(command, list) and ("uvicorn" in command or "arq" in command):
            environments.append(dict(keywords["env"]))
            return FakeProcess()
        return real_popen(command, *arguments, **keywords)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", fake_popen)
        yield environments


# The child process: like the backend, it loads a .env file first, then reads the prompts.
CHILD = """
import sys
from dotenv import load_dotenv
load_dotenv(sys.argv[1])
from ai.prompts import all_prompt_versions, prompts_folder
print(prompts_folder().resolve())
print(all_prompt_versions()["explain_ratio"])
"""


def child_sees(environment: dict, env_file: Path) -> list[str]:
    finished = subprocess.run(
        [sys.executable, "-c", CHILD, str(env_file)],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert finished.returncode == 0, finished.stderr
    return finished.stdout.split()


# Inside the fake explanations suite: start one API and one worker the way the suites do.
def start_api_and_worker(tmp_path):
    def start():
        run.start_server("postgresql://made-up/finsight_eval", 1, {})
        worker = run.Worker(
            "postgresql://made-up/finsight_eval", "redis://127.0.0.1:6379/1", {},
            tmp_path / "worker.log",
        )  # fmt: skip
        worker.log_file.close()

    return start


def test_servers_use_the_default_prompts_whatever_env_says(world, monkeypatch, capsys, tmp_path):
    # LLM_PROMPTS_FOLDER is in run.py's environment (as a .env value loaded by run.py
    # would be) and in a .env file the child loads itself.
    env_folder = make_env_folder(tmp_path / "env-prompts")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(env_folder))
    env_file = tmp_path / "child.env"
    env_file.write_text(f"LLM_PROMPTS_FOLDER={env_folder}\n")
    world.during_explanations = start_api_and_worker(tmp_path)

    arguments = ["explanations", "--no-record", "--results", str(world.results_path)]
    with capture_started_environments(monkeypatch) as environments:
        code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert len(environments) == 2, "expected one API and one worker"

    for environment in environments:
        # Set to "", never just removed: load_dotenv refills a missing variable.
        assert environment["LLM_PROMPTS_FOLDER"] == ""
        seen = child_sees(environment, env_file)
        assert seen == [str(DEFAULT_PROMPTS.resolve()), "1"]


def test_servers_use_the_prompts_folder_option(world, monkeypatch, capsys, tmp_path):
    env_folder = make_env_folder(tmp_path / "env-prompts")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(env_folder))
    env_file = tmp_path / "child.env"
    env_file.write_text(f"LLM_PROMPTS_FOLDER={env_folder}\n")
    proof_folder = make_proof_folder(tmp_path / "proof-prompts")
    world.during_explanations = start_api_and_worker(tmp_path)

    arguments = [
        "explanations", "--no-record", "--results", str(world.results_path),
        "--prompts-folder", str(proof_folder),
    ]  # fmt: skip
    with capture_started_environments(monkeypatch) as environments:
        code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert len(environments) == 2, "expected one API and one worker"

    for environment in environments:
        assert environment["LLM_PROMPTS_FOLDER"] == str(proof_folder.resolve())
        seen = child_sees(environment, env_file)
        assert seen == [str(proof_folder.resolve()), "900"]


def test_serve_sets_the_default_prompts_and_never_records(world, monkeypatch, capsys, tmp_path):
    env_folder = make_env_folder(tmp_path / "env-prompts")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(env_folder))

    def made_up_database(name):
        return f"postgresql://made-up/{name}"

    def do_nothing(*arguments, **keywords):
        return None

    monkeypatch.setattr(run, "prepare_database", made_up_database)
    monkeypatch.setattr(run, "empty_redis", do_nothing)
    # serve() sets a SIGTERM handler; keep the test process's own handler.
    monkeypatch.setattr(run.signal, "signal", do_nothing)

    with capture_started_environments(monkeypatch) as environments:
        code, output = run_main(monkeypatch, capsys, ["serve"])
    assert code == 0, output
    assert len(environments) == 2, "expected one API and one worker"
    for environment in environments:
        assert environment["LLM_PROMPTS_FOLDER"] == ""
    assert world.count("is_at_head") == 0
    assert world.count("record") == 0


# ---------- Spec 09b, R16: the judge suite ----------


def test_judge_is_the_last_suite():
    assert run.ALL_SUITES == ALL_SUITES
    assert run.ALL_SUITES[-1] == "judge"


def test_full_run_runs_the_judge_suite_last(world, monkeypatch, capsys):
    monkeypatch.setattr(run, "running_api", fake_running_api)
    code, output = run_main(monkeypatch, capsys, ["--no-record", "--results", str(world.results_path)])
    assert code == 0, output
    assert world.suite_names()[-1] == "judge"
    assert find_metric(read_results(world), "judge", "rows_total") is not None


# A fake judge suite that remembers its provider and the prompts folder it saw.
def make_judge_spy(world: FakeWorld, seen: dict):
    def fake_judge_suite(provider: str = "mock"):
        world.calls.append(("suite", "judge"))
        seen["provider"] = provider
        seen["prompts_folder"] = os.environ.get("LLM_PROMPTS_FOLDER")
        return [True, True]

    return fake_judge_suite


def test_prompts_folder_is_set_before_the_judge_suite(world, monkeypatch, capsys, tmp_path):
    # A .env value in run.py's own environment must not reach the in-process judge.
    env_folder = make_env_folder(tmp_path / "env-prompts")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(env_folder))
    seen = {}
    monkeypatch.setattr(run, "run_judge_suite", make_judge_spy(world, seen))

    arguments = ["judge", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert seen["prompts_folder"] == ""
    assert seen["provider"] == "mock"


def test_prompts_folder_option_reaches_the_judge_suite(world, monkeypatch, capsys, tmp_path):
    proof_folder = make_proof_folder(tmp_path / "proof-prompts")
    seen = {}
    monkeypatch.setattr(run, "run_judge_suite", make_judge_spy(world, seen))

    arguments = [
        "judge", "--no-record", "--results", str(world.results_path),
        "--prompts-folder", str(proof_folder),
    ]  # fmt: skip
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert seen["prompts_folder"] == str(proof_folder.resolve())


def test_judge_only_run_starts_no_server(world, monkeypatch, capsys):
    started = []

    @contextmanager
    def no_api_allowed(*arguments, **keywords):
        started.append("api")
        yield None

    def no_database_allowed(name):
        started.append(name)
        return "postgresql://made-up/never"

    monkeypatch.setattr(run, "running_api", no_api_allowed)
    monkeypatch.setattr(run, "prepare_database", no_database_allowed)

    arguments = ["judge", "--no-record", "--results", str(world.results_path)]
    with capture_started_environments(monkeypatch) as environments:
        code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert environments == []
    assert started == []
    assert world.suite_names() == ["judge"]
    results = read_results(world)
    assert results["suites"] == ["judge"]
    assert find_metric(results, "judge", "rows_passed")["value"] == 1.0


def test_judge_with_ollama_is_accepted(world, monkeypatch, capsys):
    # Spec 09b, n2: run.py judge --provider ollama.
    assert run.choose_suites(["judge", "--provider", "ollama"]) == ("ollama", ["judge"])

    seen = {}
    monkeypatch.setattr(run, "run_judge_suite", make_judge_spy(world, seen))
    arguments = ["judge", "--provider", "ollama", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert seen["provider"] == "ollama"
    assert read_results(world)["provider"] == "ollama"


def test_judge_with_ollama_and_gate_is_refused(world, monkeypatch, capsys):
    code, output = run_main(monkeypatch, capsys, ["judge", "--provider", "ollama", "--gate"])
    assert code == 2, output
    assert GATE_MOCK_ONLY in output
    assert world.suite_names() == []


# ---------- Spec 10a, R11 and R20: the red-team suite ----------


def test_red_team_runs_just_before_the_judge():
    assert run.ALL_SUITES[-2:] == ["red_team", "judge"]
    assert "red_team" in run.SUITES_WITH_OWN_SETUP


def test_full_run_runs_the_red_team_suite(world, monkeypatch, capsys):
    monkeypatch.setattr(run, "running_api", fake_running_api)
    code, output = run_main(monkeypatch, capsys, ["--no-record", "--results", str(world.results_path)])
    assert code == 0, output
    assert world.suite_names()[-2:] == ["red_team", "judge"]
    assert find_metric(read_results(world), "red_team", "rows_total") is not None


def test_red_team_with_ollama_is_accepted(world, monkeypatch, capsys):
    # Spec 10a, M8 and R20: run.py red_team --provider ollama, recorded but never gated.
    assert run.choose_suites(["red_team", "--provider", "ollama"]) == ("ollama", ["red_team"])

    seen = {}

    def fake_red_team(provider: str = "mock"):
        world.calls.append(("suite", "red_team"))
        seen["provider"] = provider
        return [True, True]

    monkeypatch.setattr(run, "run_red_team", fake_red_team)
    arguments = ["red_team", "--provider", "ollama", "--no-record", "--results", str(world.results_path)]
    code, output = run_main(monkeypatch, capsys, arguments)
    assert code == 0, output
    assert seen["provider"] == "ollama"
    assert read_results(world)["provider"] == "ollama"


def test_red_team_with_ollama_and_gate_is_refused(world, monkeypatch, capsys):
    code, output = run_main(monkeypatch, capsys, ["red_team", "--provider", "ollama", "--gate"])
    assert code == 2, output
    assert GATE_MOCK_ONLY in output
    assert world.suite_names() == []
