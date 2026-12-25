# Starts the API inside Docker as several processes (spec 15a, R1). The local start
# (uvicorn main:app) does not use this file.
#
# Python runs one thread's code at a time, so one process uses about one CPU. With several
# processes, requests no longer wait behind each other.

import os
import shutil
import sys
from pathlib import Path

PROCESSES_KEY = "API_PROCESSES"
DEFAULT_PROCESSES = "2"
# Each process may open 15 database connections and PostgreSQL allows 100, also for the
# worker.
MOST_PROCESSES = 4

# Each process writes its counters into this folder, and /metrics adds them up.
METRICS_FOLDER_KEY = "PROMETHEUS_MULTIPROC_DIR"
METRICS_FOLDER = Path("/tmp/finsight-metrics")


# How many processes to start. Stops with a clear message when the value is wrong.
def read_processes() -> int:
    text = os.environ.get(PROCESSES_KEY, DEFAULT_PROCESSES)
    allowed = []
    for number in range(1, MOST_PROCESSES + 1):
        allowed.append(str(number))
    if text not in allowed:
        raise SystemExit(
            f"{PROCESSES_KEY} must be a whole number from 1 to {MOST_PROCESSES}, not '{text}'."
        )
    return int(text)


def uvicorn_command(processes: int) -> list[str]:
    return [
        sys.executable, "-m", "uvicorn", "main:app",
        "--host", "0.0.0.0",
        "--port", "8000",
        "--workers", str(processes),
        # uvicorn replaces a process that does not answer for this many seconds.
        "--timeout-worker-healthcheck", "30",
        # No access log: it would print each search question in its URL (spec 12a).
        "--no-access-log",
        # No proxy headers: uvicorn would believe X-Forwarded-For by its own rules. The
        # rate limit reads that header itself, only from TRUSTED_PROXIES (spec 14a).
        "--no-proxy-headers",
    ]


# Old counters must go: the new processes would add them to their own.
def empty_metrics_folder(folder: Path) -> None:
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)


def start() -> None:
    processes = read_processes()
    # Load the app once here. A wrong setting then stops the start with its own message.
    # Without this, uvicorn would start a failing process again and again.
    import main  # noqa: F401

    empty_metrics_folder(METRICS_FOLDER)
    environment = dict(os.environ)
    environment[METRICS_FOLDER_KEY] = str(METRICS_FOLDER)
    command = uvicorn_command(processes)
    # Become uvicorn, so Docker's stop signal reaches it directly.
    sys.stdout.flush()
    os.execve(command[0], command, environment)


if __name__ == "__main__":
    start()
