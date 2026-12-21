"""Tests for the loop safeguards. They were written from specs/01-loop-safeguards.md
before the code. Workers may not change this file.

Run them from the project folder: .venv/bin/python -m pytest .claude/loop
"""

# The tests start the two scripts in the same way as the agents and Claude Code do.
# LOOP_RUNS_DIR and LOOP_COUNTS_DIR point them at an empty folder for each test.

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

LOOP = Path(__file__).parent
PROJECT = LOOP.parents[1]
SETTINGS = PROJECT / ".claude" / "settings.json"


# Python answers 2 for a missing file, which would look like "refused" or "blocked".
@pytest.fixture(autouse=True)
def scripts_exist():
    assert (LOOP / "rounds.py").exists()
    assert (LOOP / "guard.py").exists()


# ---------- The round log ----------


@pytest.fixture
def rounds(tmp_path):
    """Run rounds.py and return its exit code and the lines it printed."""

    def run(*words):
        result = subprocess.run(
            [sys.executable, LOOP / "rounds.py", *words],
            env={**os.environ, "LOOP_RUNS_DIR": str(tmp_path)},
            capture_output=True,
            text=True,
        )
        return result.returncode, (result.stdout + result.stderr).strip().splitlines()

    return run


# Add one round and return the last line, which is the answer.
def add(rounds, check, problems):
    code, lines = rounds("add", "01", "--check", check, "--open", problems)
    assert code == 0, lines
    return lines[-1]


# Each case: size, the checks with their open problems, and the answer after each one.
CASES = {
    "progress until done": (
        "M",
        [
            ("verifier", "a,b,c"),
            ("verifier", "a"),
            ("verifier", "none"),
            ("judge", "none"),
            ("review", "none"),
        ],
        [
            "CONTINUE (3 rounds left)",
            "CONTINUE (3 rounds left)",
            "CONTINUE (verifier is clean)",
            "CONTINUE (judge is clean)",
            "STOP: DONE",
        ],
    ),
    "budget grows to 6 and is then used up": (
        "S",
        [
            ("verifier", "a,b,c,d,e"),
            ("verifier", "b,c,d,e"),
            ("verifier", "c,d,e"),
            ("verifier", "d,e"),
            ("verifier", "e"),
            ("verifier", "e"),
        ],
        [
            "CONTINUE (2 rounds left)",
            "CONTINUE (2 rounds left)",
            "CONTINUE (2 rounds left)",
            "CONTINUE (2 rounds left)",
            "CONTINUE (1 round left)",
            "STOP: BUDGET",
        ],
    ),
    "no progress comes before budget": (
        "S",
        [("judge", "a"), ("judge", "b"), ("judge", "c")],
        ["CONTINUE (2 rounds left)", "CONTINUE (1 round left)", "STOP: NO_PROGRESS"],
    ),
    "a problem that comes back twice": (
        "L",
        [("verifier", p) for p in ("a,b,c", "b,c", "a", "b", "a")],
        [
            "CONTINUE (4 rounds left)",
            "CONTINUE (4 rounds left)",
            "CONTINUE (3 rounds left)",
            "CONTINUE (2 rounds left)",
            "STOP: REPEATED",
        ],
    ),
    "coming back twice stops even when problems go down": (
        "L",
        [("verifier", p) for p in ("a,b,c,d,e", "b,c,d,e", "a,b,c", "b,c", "a")],
        [
            "CONTINUE (4 rounds left)",
            "CONTINUE (4 rounds left)",
            "CONTINUE (3 rounds left)",
            "CONTINUE (2 rounds left)",
            "STOP: REPEATED",
        ],
    ),
    "one round without progress is allowed": (
        "M",
        [("verifier", "a"), ("verifier", "a")],
        ["CONTINUE (3 rounds left)", "CONTINUE (2 rounds left)"],
    ),
    "each check is compared only with itself": (
        "M",
        [("verifier", "none"), ("judge", "a"), ("verifier", "b,c"), ("verifier", "b")],
        [
            "CONTINUE (verifier is clean)",
            "CONTINUE (3 rounds left)",
            "CONTINUE (3 rounds left)",
            "CONTINUE (3 rounds left)",
        ],
    ),
    "a clean verifier does not restart the review": (
        "S",
        [
            ("review", "a"),
            ("verifier", "none"),
            ("review", "b"),
            ("verifier", "none"),
            ("review", "c"),
        ],
        [
            "CONTINUE (2 rounds left)",
            "CONTINUE (verifier is clean)",
            "CONTINUE (1 round left)",
            "CONTINUE (verifier is clean)",
            "STOP: NO_PROGRESS",
        ],
    ),
    "not done before the verifier and the judge were clean": (
        "S",
        [
            ("review", "none"),
            ("verifier", "none"),
            ("review", "none"),
            ("judge", "none"),
            ("review", "none"),
        ],
        [
            "CONTINUE (review is clean)",
            "CONTINUE (verifier is clean)",
            "CONTINUE (review is clean)",
            "CONTINUE (judge is clean)",
            "STOP: DONE",
        ],
    ),
    "not done before the verifier was clean": (
        "S",
        [("judge", "none"), ("review", "none"), ("verifier", "none"), ("review", "none")],
        [
            "CONTINUE (judge is clean)",
            "CONTINUE (review is clean)",
            "CONTINUE (verifier is clean)",
            "STOP: DONE",
        ],
    ),
    "not done while the judge has an open problem": (
        "S",
        [
            ("verifier", "none"),
            ("judge", "a"),
            ("review", "none"),
            ("judge", "none"),
            ("review", "none"),
        ],
        [
            "CONTINUE (verifier is clean)",
            "CONTINUE (2 rounds left)",
            "CONTINUE (review is clean)",
            "CONTINUE (judge is clean)",  # The review has not seen this fix.
            "STOP: DONE",
        ],
    ),
    "a problem after a clean review needs a new review": (
        "S",
        [
            ("verifier", "none"),
            ("judge", "a"),
            ("review", "none"),
            ("judge", "b"),
            ("judge", "none"),
            ("review", "none"),
        ],
        [
            "CONTINUE (verifier is clean)",
            "CONTINUE (2 rounds left)",
            "CONTINUE (review is clean)",
            "CONTINUE (1 round left)",
            "CONTINUE (judge is clean)",
            "STOP: DONE",
        ],
    ),
    "each clean check starts a new stage": (
        "S",
        [
            ("verifier", "a"),
            ("verifier", "none"),
            ("judge", "b,c"),
            ("verifier", "none"),
            ("judge", "none"),
            ("review", "d,e,f"),
            ("review", "none"),
        ],
        [
            "CONTINUE (2 rounds left)",
            "CONTINUE (verifier is clean)",
            "CONTINUE (2 rounds left)",
            "CONTINUE (verifier is clean)",
            "CONTINUE (judge is clean)",
            "CONTINUE (2 rounds left)",
            "STOP: DONE",
        ],
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_answers_after_each_round(rounds, name):
    size, steps, expected = CASES[name]
    assert rounds("start", "01", "--size", size)[0] == 0
    answers = [add(rounds, check, problems) for check, problems in steps]
    assert answers == expected


def test_a_feature_never_has_more_than_12_rounds(rounds):
    rounds("start", "01", "--size", "S")
    for number in range(1, 12):
        assert add(rounds, "verifier", f"problem-{number}").startswith("CONTINUE")
        assert add(rounds, "verifier", "none") == "CONTINUE (verifier is clean)"
    assert add(rounds, "verifier", "problem-12") == "STOP: BUDGET"


# "Rounds left" must also respect the limit of 12 rounds for the whole feature.
def test_rounds_left_counts_the_feature_limit(rounds):
    rounds("start", "01", "--size", "S")
    for number in range(1, 11):
        add(rounds, "verifier", f"problem-{number}")
        add(rounds, "verifier", "none")
    assert add(rounds, "verifier", "problem-11") == "CONTINUE (1 round left)"


def test_each_round_shows_open_fixed_new_and_returned(rounds):
    rounds("start", "01", "--size", "L")
    add(rounds, "verifier", "a, b")
    add(rounds, "verifier", "b, c")
    code, lines = rounds("add", "01", "--check", "verifier", "--open", "a, c")
    shown = "\n".join(lines).lower()
    assert "open: a, c" in shown
    assert "fixed: b" in shown
    assert "new: none" in shown
    assert "returned: a" in shown
    # "show" prints the history and the same last line.
    code, history = rounds("show", "01")
    assert code == 0
    assert history[-1] == lines[-1]
    assert "\n".join(history).lower().count("open:") == 3


# Only the judge can say that the judge's problem is fixed.
def test_a_problem_returns_only_after_its_own_check_was_clean(rounds):
    rounds("start", "01", "--size", "M")
    add(rounds, "judge", "a")
    add(rounds, "verifier", "none")
    lines = rounds("add", "01", "--check", "judge", "--open", "a")[1]
    assert "returned: none" in "\n".join(lines).lower()
    add(rounds, "judge", "none")
    # Another check may find it again.
    lines = rounds("add", "01", "--check", "verifier", "--open", "a")[1]
    assert "returned: a" in "\n".join(lines).lower()


# The budget grows before the check for "all rounds used".
def test_progress_in_the_last_round_gives_one_more(rounds):
    rounds("start", "01", "--size", "S")
    add(rounds, "verifier", "a,b,c")
    assert add(rounds, "verifier", "a,b,c") == "CONTINUE (1 round left)"
    assert add(rounds, "verifier", "a,b") == "CONTINUE (1 round left)"


def test_history_is_a_correct_table(rounds):
    rounds("start", "01", "--size", "S")
    add(rounds, "verifier", "two\nlines, b")
    rounds("stop", "01", "--why", "this | or\nthat")
    table = rounds("show", "01")[1][:-1]
    assert [line.count("|") for line in table] == [5, 5, 5, 5]


def test_same_problem_written_differently_counts_once(rounds):
    rounds("start", "01", "--size", "S")
    lines = rounds("add", "01", "--check", "verifier", "--open", " R3, r3 ,test_x")[1]
    assert "open: r3, test_x" in "\n".join(lines).lower()
    lines = rounds("add", "01", "--check", "verifier", "--open", "TEST_X,R3")[1]
    assert "new: none" in "\n".join(lines).lower()


def test_stop_and_resume(rounds):
    rounds("start", "01", "--size", "S")
    add(rounds, "verifier", "a")
    add(rounds, "verifier", "b")
    add(rounds, "verifier", "a")  # Two rounds without progress, and "a" came back once.
    code, lines = rounds("resume", "01", "--why", "Nilesh chose option 2")
    assert (code, lines[-1]) == (0, "CONTINUE (3 rounds left)")
    assert add(rounds, "verifier", "b") == "CONTINUE (2 rounds left)"
    # The count of returned problems started again, so this is the first return of "a".
    assert add(rounds, "verifier", "a") == "CONTINUE (1 round left)"
    code, lines = rounds("stop", "01", "--why", "needs a password decision")
    assert (code, lines[-1]) == (0, "STOP: BLOCKED")
    history = "\n".join(rounds("show", "01")[1])
    assert "Nilesh chose option 2" in history
    assert "needs a password decision" in history


def test_problems_stay_open_after_resume(rounds):
    rounds("start", "01", "--size", "S")
    add(rounds, "verifier", "none")
    add(rounds, "judge", "none")
    add(rounds, "judge", "a")
    rounds("stop", "01", "--why", "question")
    rounds("resume", "01", "--why", "answer")
    assert add(rounds, "review", "none") == "CONTINUE (review is clean)"
    # The clean verifier check from before the stop still counts.
    add(rounds, "judge", "none")
    assert add(rounds, "review", "none") == "STOP: DONE"


# After resume the 12 rounds are counted from zero again.
def test_resume_gives_new_rounds_after_the_feature_limit(rounds):
    rounds("start", "01", "--size", "S")
    for number in range(1, 13):
        add(rounds, "verifier", f"problem-{number}")
        if number < 12:
            add(rounds, "verifier", "none")
    assert rounds("resume", "01", "--why", "yes")[1][-1] == "CONTINUE (3 rounds left)"
    assert add(rounds, "verifier", "problem-13") == "CONTINUE (2 rounds left)"


WRONG_USE = {
    "add before start": ([], ["add", "01", "--check", "verifier", "--open", "a"]),
    "show before start": ([], ["show", "01"]),
    "stop before start": ([], ["stop", "01", "--why", "x"]),
    "resume before start": ([], ["resume", "01", "--why", "x"]),
    "unknown size": ([], ["start", "01", "--size", "XL"]),
    "a name that leaves the folder": ([], ["start", "../01", "--size", "S"]),
    "second start": (["start"], ["start", "01", "--size", "S"]),
    "unknown check": (["start"], ["add", "01", "--check", "friend", "--open", "a"]),
    "no list of problems": (["start"], ["add", "01", "--check", "verifier"]),
    "empty list": (["start"], ["add", "01", "--check", "verifier", "--open", " "]),
    "a table sign in an id": (["start"], ["add", "01", "--check", "judge", "--open", "a|b"]),
    "empty id": (["start"], ["add", "01", "--check", "verifier", "--open", "a,,b"]),
    "none with an id": (["start"], ["add", "01", "--check", "verifier", "--open", "none, R3"]),
    "resume before the end": (["start"], ["resume", "01", "--why", "x"]),
    "add after the end": (["start", "stop"], ["add", "01", "--check", "judge", "--open", "a"]),
    "stop after the end": (["start", "stop"], ["stop", "01", "--why", "x"]),
}


@pytest.mark.parametrize("name", WRONG_USE)
def test_wrong_use_is_refused_and_changes_nothing(rounds, tmp_path, name):
    before, words = WRONG_USE[name]
    if "start" in before:
        rounds("start", "01", "--size", "M")
    if "stop" in before:
        rounds("stop", "01", "--why", "question")
    saved = {path: path.read_text() for path in tmp_path.rglob("*") if path.is_file()}
    code, lines = rounds(*words)
    assert code == 2
    assert lines and "Traceback" not in "\n".join(lines)
    assert {p: p.read_text() for p in tmp_path.rglob("*") if p.is_file()} == saved


# ---------- The action guard ----------


@pytest.fixture
def guard(tmp_path):
    """Send one hook message to guard.py, like Claude Code does."""

    def send(tool, tool_input, agent="agent-1", kind="worker", event="PreToolUse"):
        message = {
            "session_id": "session-1",
            "hook_event_name": event,
            "tool_name": tool,
            "tool_input": tool_input,
        }
        if agent is not None:
            message["agent_id"] = agent
            message["agent_type"] = kind
        return send_raw(json.dumps(message), tmp_path)

    return send


def send_raw(text, folder):
    return subprocess.run(
        [sys.executable, LOOP / "guard.py"],
        input=text,
        env={**os.environ, "LOOP_COUNTS_DIR": str(folder)},
        capture_output=True,
        text=True,
    )


TEST_COMMAND = {"command": "pytest tests/test_main.py"}
EDIT = {"file_path": "/x/main.py", "old_string": "a", "new_string": "b"}


def codes(guard, times, *inputs, **options):
    return [guard(*inputs, **options).returncode for _ in range(times)]


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Bash", TEST_COMMAND),
        ("Read", {"file_path": "/x/main.py"}),
        ("Grep", {"pattern": "a"}),
        ("Glob", {"pattern": "*.py"}),
        ("Edit", EDIT),
        ("Write", {"file_path": "/x/a.py", "content": "a"}),
    ],
)
def test_fourth_identical_action_is_blocked(guard, tool, tool_input):
    assert codes(guard, 3, tool, tool_input) == [0, 0, 0]
    blocked = guard(tool, tool_input)
    assert blocked.returncode == 2
    assert "4" in blocked.stderr and "report" in blocked.stderr.lower()
    # A blocked attempt counts too, so the next one is also blocked.
    assert guard(tool, tool_input).returncode == 2


def test_different_actions_are_counted_separately(guard):
    for number in range(10):
        assert guard("Bash", {"command": f"echo {number}"}).returncode == 0
    # The same file, but another part of it.
    for offset in range(10):
        assert guard("Read", {"file_path": "/x/a.py", "offset": offset}).returncode == 0


def test_only_the_command_counts_for_bash(guard):
    for number in range(3):
        words = {"command": f" ls{' ' * number}", "description": f"text {number}", "timeout": number}
        assert guard("Bash", words).returncode == 0
    assert guard("Bash", {"command": "ls"}).returncode == 2


@pytest.mark.parametrize("change", ["Edit", "Write"])
def test_a_successful_change_allows_testing_again(guard, change):
    for number in range(5):
        assert codes(guard, 3, "Bash", TEST_COMMAND) == [0, 0, 0]
        changed = {"file_path": "/x/a.py", "content": str(number)}
        assert guard(change, changed).returncode == 0
        assert guard(change, changed, event="PostToolUse").returncode == 0


def test_an_edit_that_did_not_succeed_resets_nothing(guard):
    codes(guard, 3, "Bash", TEST_COMMAND)
    guard("Edit", EDIT)  # No PostToolUse message follows.
    assert guard("Bash", TEST_COMMAND).returncode == 2


def test_same_edit_is_blocked_even_with_other_edits_between(guard):
    for number in range(3):
        assert guard("Edit", EDIT).returncode == 0
        guard("Edit", EDIT, event="PostToolUse")
        other = {**EDIT, "new_string": f"other {number}"}
        assert guard("Edit", other).returncode == 0
        guard("Edit", other, event="PostToolUse")
    assert guard("Edit", EDIT).returncode == 2


def test_agents_are_counted_separately(guard):
    assert codes(guard, 2, "Bash", TEST_COMMAND, agent="agent-1") == [0, 0]
    assert codes(guard, 2, "Bash", TEST_COMMAND, agent="agent-2") == [0, 0]
    # An edit by one agent does not reset the other one.
    guard("Bash", TEST_COMMAND, agent="agent-1")
    guard("Edit", EDIT, agent="agent-2", event="PostToolUse")
    assert guard("Bash", TEST_COMMAND, agent="agent-1").returncode == 2


def test_main_session_and_orchestrator_are_never_blocked(guard):
    assert codes(guard, 6, "Bash", TEST_COMMAND, agent=None) == [0] * 6
    assert codes(guard, 6, "Bash", TEST_COMMAND, agent="") == [0] * 6
    assert codes(guard, 6, "Bash", TEST_COMMAND, kind="orchestrator") == [0] * 6


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"agent_id": "a"}'])
def test_bad_input_never_blocks(tmp_path, text):
    result = send_raw(text, tmp_path)
    assert result.returncode == 1
    assert result.stderr.strip()


def test_damaged_count_file_starts_again(guard, tmp_path):
    codes(guard, 3, "Bash", TEST_COMMAND)
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files
    for path in files:
        path.write_text("{broken")
    assert codes(guard, 4, "Bash", TEST_COMMAND) == [0, 0, 0, 2]


def test_actions_are_stored_only_as_fingerprints(guard, tmp_path):
    guard("Bash", {"command": "echo very-private-words"})
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert "very-private-words" not in path.read_text()


def test_actions_at_the_same_moment_are_all_counted(tmp_path):
    message = {
        "session_id": "s",
        "agent_id": "a",
        "agent_type": "worker",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": TEST_COMMAND,
    }
    running = []
    for _ in range(40):
        process = subprocess.Popen(
            [sys.executable, LOOP / "guard.py"],
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "LOOP_COUNTS_DIR": str(tmp_path)},
        )
        process.stdin.write(json.dumps(message).encode())
        process.stdin.close()
        running.append(process)
    assert sorted(process.wait() for process in running) == [0] * 3 + [2] * 37


# ---------- The hook in settings.json ----------


def hook_commands():
    hooks = json.loads(SETTINGS.read_text())["hooks"]
    commands = []
    for event in ("PreToolUse", "PostToolUse"):
        for group in hooks[event]:
            commands += [(event, group["matcher"], hook["command"]) for hook in group["hooks"]]
    return commands


def run_hook(command, project, folder, counts):
    message = {
        "session_id": "s",
        "agent_id": "a",
        "agent_type": "worker",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": TEST_COMMAND,
    }
    return subprocess.run(
        ["sh", "-c", command],
        input=json.dumps(message),
        cwd=folder,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(project), "LOOP_COUNTS_DIR": str(counts)},
        capture_output=True,
        text=True,
    ).returncode


def test_hook_covers_the_right_tools():
    matchers = {event: matcher.split("|") for event, matcher, _ in hook_commands()}
    assert {"Bash", "Read", "Grep", "Glob", "Edit", "Write"} == set(matchers["PreToolUse"])
    assert {"Edit", "Write"} <= set(matchers["PostToolUse"])


# A folder name with a space, and starting from backend/, must both work.
def test_hook_works_from_another_folder(tmp_path):
    command = hook_commands()[0][2]
    project = tmp_path / "a project"
    (project / ".claude" / "loop").mkdir(parents=True)
    (project / "backend").mkdir()
    script = (LOOP / "guard.py").read_text()
    (project / ".claude" / "loop" / "guard.py").write_text(script)
    counts = tmp_path / "counts"
    results = [run_hook(command, project, project / "backend", counts) for _ in range(4)]
    assert results == [0, 0, 0, 2]


# Python answers 2 for a missing file, and 2 means "block". That would stop all work.
def test_missing_script_blocks_nothing(tmp_path):
    for _, _, command in hook_commands():
        assert run_hook(command, tmp_path / "empty", tmp_path, tmp_path) == 0
