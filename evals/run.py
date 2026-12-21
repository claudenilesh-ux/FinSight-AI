"""Run the evals against the real API: .venv/bin/python evals/run.py

Four suites: correctness, edge_cases, end_to_end and explanations.
For the real local model: evals/run.py --provider ollama
To run one suite, add its name. To start the API for browser checks, add "serve".
See evals/README.md.
"""

# How to read this file: start at the bottom with main().
#
# The evals use their own database, finsight_eval, and "serve" uses finsight_serve.
# Both start empty every time. Your cases are never touched.

import json
import os
import socket
import subprocess
import sys
import time
import traceback
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import httpx2
import pymupdf
from dotenv import load_dotenv
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import OperationalError

import end_to_end
import explanations

EVALS = Path(__file__).parent
BACKEND = EVALS.parent / "backend"
SAMPLES = EVALS.parent / "samples"
SERVE_PORT = 8100


# ---------- The database and the server ----------


# Create an empty database with the newest tables. The old one is deleted first, because
# Alembic does not notice when a migration was edited after it had already run.
def prepare_database(name: str) -> str:
    # Never delete anything but the two eval databases.
    assert name in ("finsight_eval", "finsight_serve")
    load_dotenv(EVALS.parent / ".env")
    app_url = make_url(os.environ["DATABASE_URL"])
    eval_url = app_url.set(database=name)

    # Databases cannot be created or deleted inside a transaction, hence AUTOCOMMIT.
    engine = create_engine(app_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        try:
            connection.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        except OperationalError as error:
            raise SystemExit(f"{name} is in use. Stop the other eval run first.") from error
        connection.execute(text(f"CREATE DATABASE {name}"))

    url = eval_url.render_as_string(hide_password=False)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
        capture_output=True,
        text=True,
    )
    return url


# Ask the computer for a port that nobody is using.
def find_free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def server_command(port: int) -> list[str]:
    command = [sys.executable, "-m", "uvicorn", "main:app"]
    return command + ["--port", str(port), "--log-level", "warning"]


# The evals use the mock language model unless extra_env says otherwise,
# whatever the .env file says.
def start_server(database_url: str, port: int, extra_env: dict) -> subprocess.Popen:
    env = {**os.environ, "LLM_PROVIDER": "mock", "LLM_MOCK_MODE": "normal"}
    env.update(extra_env)
    env["DATABASE_URL"] = database_url
    return subprocess.Popen(server_command(port), cwd=BACKEND, env=env)


# Start the API, wait until it answers, and stop it at the end.
@contextmanager
def running_api(extra_env: dict | None = None, timeout: int = 30):
    if extra_env is None:
        extra_env = {}
    port = find_free_port()
    server = start_server(prepare_database("finsight_eval"), port, extra_env)
    try:
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=timeout) as api:
            wait_until_ready(api, server)
            yield api
    finally:
        server.terminate()
        server.wait()


def wait_until_ready(api, server: subprocess.Popen) -> None:
    for _ in range(100):
        if server.poll() is not None:
            raise RuntimeError("The API stopped while starting. See the error above.")
        try:
            api.get("/health")
            return
        except httpx2.TransportError:
            time.sleep(0.2)
    raise RuntimeError("The API did not start within 20 seconds.")


# ---------- Suites written as JSON: correctness and edge cases ----------


def make_pdf(page_text: str) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        if page_text != "":
            page.insert_text((60, 60), page_text)
        # The simple built-in font cannot draw every character, and long text does not fit.
        # Read the page back, so that a case never tests something else than it says.
        if page.get_text().split() != page_text.split():
            raise ValueError(f"This text does not fit in the made-up PDF: {page_text!r}")
        return pdf.tobytes()


# An upload is the name of a sample file, or {"text": "..."} for a small made-up PDF.
def upload(api, case_id: str, item, number: int) -> None:
    if isinstance(item, str):
        filename = item
        content = (SAMPLES / item).read_bytes()
    else:
        filename = f"made-up-{number}.pdf"
        content = make_pdf(item["text"])
    response = api.post(f"/cases/{case_id}/documents", files={"file": (filename, content)})
    assert response.status_code == 201, f"upload of {filename} was refused: {response.text}"


# Compare amounts as numbers, so "100" and "100.00" are the same. None means "no value".
def same_amount(actual: str | None, expected: str | None) -> bool:
    if actual is None or expected is None:
        return actual is None and expected is None
    return Decimal(actual) == Decimal(expected)


def check_amounts(kind: str, actual: dict, expected: dict) -> None:
    for name, amount in expected.items():
        assert name in actual, f"{kind} {name} does not exist"
        message = f"{kind} {name}: expected {amount}, got {actual[name]}"
        assert same_amount(actual[name], amount), message


def run_json_case(api, case: dict) -> None:
    new_case = {**end_to_end.NEW_CASE, **case.get("case", {})}
    created = api.post("/cases", json=new_case)
    expected_status = case.get("create_status", 201)
    message = f"creating the case: expected {expected_status}, got {created.status_code}"
    assert created.status_code == expected_status, message
    if expected_status != 201:
        return

    case_id = created.json()["id"]
    for number, item in enumerate(case["upload"], start=1):
        upload(api, case_id, item, number)
    analysis = end_to_end.get_analysis(api, case_id)

    ratios = {ratio["name"]: ratio["value"] for ratio in analysis["ratios"]}
    check_amounts("ratio", ratios, case.get("ratios", {}))

    figures = {figure["name"]: figure["amount"] for figure in analysis["figures"]}
    check_amounts("figure", figures, case.get("figures", {}))

    if "needs_review" in case:
        flagged = [ratio["name"] for ratio in analysis["ratios"] if ratio["needs_review"]]
        message = f"needs review: expected {case['needs_review']}, got {flagged}"
        assert sorted(flagged) == sorted(case["needs_review"]), message

    if "warnings" in case:
        found = analysis["warnings"]
        assert len(found) == case["warnings"], f"expected {case['warnings']} warnings, got {found}"


# ---------- Running and scoring ----------


# Run one case. Returns True when it passed. Any error counts as a failure.
def passed(name: str, function, *inputs) -> bool:
    try:
        function(*inputs)
    except Exception as error:
        # Show the exact line that failed, because many asserts have no message.
        failed_line = traceback.extract_tb(error.__traceback__)[-1].line
        print(f"  FAIL  {name}\n        {type(error).__name__}: {error}\n        at: {failed_line}")
        return False
    print(f"  pass  {name}")
    return True


def run_json_suite(api, suite: str) -> list[bool]:
    known_keys = {
        "name", "case", "create_status", "upload", "ratios", "figures", "needs_review", "warnings"
    }  # fmt: skip
    results = []
    for case in json.loads((EVALS / f"{suite}.json").read_text()):
        # A misspelled key would silently check nothing.
        unknown = set(case) - known_keys
        if unknown:
            raise SystemExit(f"Unknown keys in {suite}.json, case '{case['name']}': {unknown}")
        results.append(passed(case["name"], run_json_case, api, case))
    return results


def run_stories(api) -> list[bool]:
    results = []
    for name, function in vars(end_to_end).items():
        if name.startswith("story_"):
            results.append(passed(function.__doc__ or name, function, api))
    return results


# Run the explanation cases of one mock mode, each on a server in that mode.
def run_explanations() -> list[bool]:
    results = []
    for mode in ("normal", "invent", "broken"):
        server_mode = {"normal": "normal", "invent": "invent_number", "broken": "broken_json"}
        with running_api({"LLM_MOCK_MODE": server_mode[mode]}, timeout=120) as api:
            for name, function in vars(explanations).items():
                if name.startswith(f"{mode}_"):
                    results.append(passed(function.__doc__ or name, function, api))
    return results


# A real local model through Ollama, on Nilesh's computer. Pass mark: 10 of 12 "ok".
def run_ollama() -> bool:
    with running_api({"LLM_PROVIDER": "ollama"}, timeout=120) as api:
        counts = explanations.ollama_score(api)
    total = sum(counts.values())
    print(f"\nOllama: {counts['ok']} ok, {counts['withheld']} withheld, "
          f"{counts['unavailable']} unavailable, of {total}")
    everything_passed = total == 12 and counts["ok"] >= 10
    print("PASS" if everything_passed else "FAIL")
    return everything_passed


def run_suites(names: list[str]) -> bool:
    scores = {}
    api_suites = []
    for suite in names:
        if suite != "explanations":
            api_suites.append(suite)
    if api_suites:
        with running_api() as api:
            for suite in api_suites:
                print(f"\n{suite}")
                if suite == "end_to_end":
                    scores[suite] = run_stories(api)
                else:
                    scores[suite] = run_json_suite(api, suite)
    if "explanations" in names:
        print("\nexplanations")
        scores["explanations"] = run_explanations()

    print("\nScores")
    everything_passed = True
    for suite, results in scores.items():
        print(f"  {suite}: {sum(results)} of {len(results)}")
        # An empty suite proves nothing, so it does not pass.
        if not results or not all(results):
            everything_passed = False
    print("PASS" if everything_passed else "FAIL")
    return everything_passed


# Keep the API running for browser checks. Stop it with Ctrl+C or kill.
def serve() -> None:
    os.environ["DATABASE_URL"] = prepare_database("finsight_serve")
    # Browser checks use the mock language model, whatever .env says.
    os.environ["LLM_PROVIDER"] = "mock"
    os.environ["LLM_MOCK_MODE"] = "normal"
    print(f"API with the eval database: http://127.0.0.1:{SERVE_PORT}", flush=True)
    os.chdir(BACKEND)
    # Replace this program with the server, so that stopping it leaves nothing running.
    command = server_command(SERVE_PORT)
    os.execv(command[0], command)


def main() -> None:
    all_suites = ["correctness", "edge_cases", "end_to_end", "explanations"]
    chosen = sys.argv[1:]
    if chosen == ["serve"]:
        serve()
        return
    if chosen == ["--provider", "ollama"]:
        if not run_ollama():
            raise SystemExit(1)
        return
    for name in chosen:
        if name not in all_suites:
            raise SystemExit(f"Unknown suite '{name}'. Choose from: {', '.join(all_suites)}, serve")
    if not run_suites(chosen or all_suites):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
