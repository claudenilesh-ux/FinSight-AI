"""The start of the API as several processes (spec 15a, R1)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import start_api

BACKEND = Path(__file__).resolve().parents[1]


def test_two_processes_by_default(monkeypatch):
    monkeypatch.delenv("API_PROCESSES", raising=False)
    assert start_api.read_processes() == 2


@pytest.mark.parametrize("text", ["1", "2", "3", "4"])
def test_one_to_four_processes(monkeypatch, text):
    monkeypatch.setenv("API_PROCESSES", text)
    assert start_api.read_processes() == int(text)


@pytest.mark.parametrize("text", ["", "0", "5", "-1", "2.0", " 2", "two", "²"])
def test_other_values_stop_the_start(monkeypatch, text):
    monkeypatch.setenv("API_PROCESSES", text)
    with pytest.raises(SystemExit) as caught:
        start_api.read_processes()
    assert str(caught.value) == f"API_PROCESSES must be a whole number from 1 to 4, not '{text}'."


# Runs start() without really becoming uvicorn, and gives what it would have run.
def started_with(monkeypatch, tmp_path) -> dict:
    seen = {}

    def fake_execve(program, command, environment):
        seen["program"] = program
        seen["command"] = command
        seen["environment"] = environment

    monkeypatch.setattr(os, "execve", fake_execve)
    monkeypatch.setattr(start_api, "METRICS_FOLDER", tmp_path / "metrics")
    start_api.start()
    return seen


def test_the_command_and_its_metrics_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("API_PROCESSES", "3")
    old_file = tmp_path / "metrics" / "counter_7.db"
    old_file.parent.mkdir()
    old_file.write_bytes(b"old counters")

    seen = started_with(monkeypatch, tmp_path)

    command = seen["command"]
    assert command[1:4] == ["-m", "uvicorn", "main:app"]
    assert command[command.index("--workers") + 1] == "3"
    # Without these two, questions reach the log and visitors can fake their address.
    assert "--no-access-log" in command
    assert "--no-proxy-headers" in command
    assert seen["environment"]["PROMETHEUS_MULTIPROC_DIR"] == str(tmp_path / "metrics")
    assert list((tmp_path / "metrics").iterdir()) == []
    # Only the new process gets the folder: this one has already made its counters.
    assert "PROMETHEUS_MULTIPROC_DIR" not in os.environ
    # uvicorn's own 5 seconds could end a process that is only busy.
    assert command[command.index("--timeout-worker-healthcheck") + 1] == "30"


# A wrong setting must end the program itself. If only uvicorn's processes met it, uvicorn
# would start them again and again. So each start is run for real here.
@pytest.mark.parametrize(
    "command",
    [["start_api.py"], ["-c", "import main"], ["-c", "import worker"]],
    ids=["start_api", "main", "worker"],
)
def test_a_wrong_setting_ends_each_start(command):
    environment = {**os.environ, "ANALYSIS_CACHE": "maybe"}
    result = subprocess.run(
        [sys.executable] + command,
        cwd=BACKEND, env=environment, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 1
    assert "ANALYSIS_CACHE must be on or off, not 'maybe'." in result.stderr
    assert "Started parent process" not in result.stderr
