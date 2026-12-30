"""Run the evals against the real API: .venv/bin/python evals/run.py

Sixteen suites: correctness, edge_cases, end_to_end, jobs, explanations, retrieval, ask, agent,
multi_agent, red_team, judge, failover, cache_budget, observability, tracing and mcp.
For a real model: evals/run.py --provider ollama (explanations),
evals/run.py ask --provider ollama (questions with citations, spec 06),
evals/run.py agent --provider ollama (the credit memo agent, spec 07)
evals/run.py multi_agent --provider ollama (the multi-agent review, spec 08a)
evals/run.py review_repeats --provider gemini (reviews of A and N five times each; Gemini only)
evals/run.py judge --provider ollama (the memo judge, spec 09b; runs in this process)
and evals/run.py red_team --provider ollama (the attack suite, spec 10a; never gated).
Each also with --provider gemini (spec 11e: Google's Gemini, key in .env, sample data only).
For the retrieval suite with the real embedding model: evals/run.py retrieval --embedding ollama
and with a reranker (spec 06b): evals/run.py retrieval --reranker cross_encoder --no-record
(--reranker none, lexical or cross_encoder; none by default).
To run one suite, add its name. To start the API for browser checks, add "serve".

Every run writes a results file and is recorded in the app database (spec 09a).
Options: --gate [--baseline PATH] compares the scores with evals/baseline.json,
--results PATH (where the results file goes), --no-record (no record in the database)
and --prompts-folder PATH (load the prompts from another folder; for the gate's proof).
See evals/README.md.
"""

# How to read this file: start at the bottom with main().
#
# The evals use their own database, finsight_eval, and "serve" uses finsight_serve.
# Both start empty every time. Your cases are never touched.
# The same goes for the job queue: the evals use Redis database 1 and "serve" uses 2,
# so your own worker (database 0) never takes their jobs.

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import httpx2
import pymupdf
from dotenv import load_dotenv
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import OperationalError

import agent
import ask
import end_to_end
import explanations
import cache_budget
import failover
import repeat_reviews
import observability_eval
import tracing_eval
import mcp_eval
import gate
import job_stories
import judge
import metrics
from real_model import REAL_MODELS, is_real_model
import multi_agent
import red_team
import retrieval

# The backend's own code, for the prompt versions and the eval history (spec 09a).
# Added at the end, so the eval modules of this folder always come first.
sys.path.append(str(Path(__file__).resolve().parent.parent / "backend"))
from ai.prompts import PROMPTS_FOLDER, all_prompt_versions  # noqa: E402
from database.eval_history import is_at_head, record_eval_run  # noqa: E402

EVALS = Path(__file__).parent
BACKEND = EVALS.parent / "backend"
SAMPLES = EVALS.parent / "samples"
SERVE_PORT = 8100
EVAL_REDIS_DB = 1
SERVE_REDIS_DB = 2
LOG_FOLDER = Path(os.environ.get("TMPDIR", "/tmp")) / "finsight-eval-workers"
MOCK_EMBEDDING_MODEL = "mock-hash-v1"
# Spec 06b: the reranker settings of every API and worker the evals start.
RERANKERS = ("none", "lexical", "cross_encoder")
RERANK_CANDIDATES = "20"
RERANK_TIMEOUT_SECONDS = "10"
# The default model folder (spec 06b, R1), where the download command puts the model.
RERANKER_CACHE_FOLDER = Path(__file__).resolve().parent.parent / ".cache" / "reranker"
DEFAULT_OLLAMA_EMBED_MODEL = "nomic-embed-text"

ALL_SUITES = [
    "correctness", "edge_cases", "end_to_end", "jobs", "explanations", "retrieval", "ask",
    "agent", "multi_agent", "failover", "cache_budget", "observability", "tracing", "mcp",
    "red_team", "judge",
]  # fmt: skip
# The suites that start their own APIs and workers (the rest share one API), and the
# judge, which runs in this process with no API, worker, database or Redis (spec 09b).
# red_team runs part of its rows in this process and starts its own APIs (spec 10a).
SUITES_WITH_OWN_SETUP = (
    "explanations", "jobs", "retrieval", "ask", "agent", "multi_agent", "red_team", "judge",
    "failover", "cache_budget", "observability", "tracing", "mcp",
)  # fmt: skip
DEFAULT_RESULTS = LOG_FOLDER / "eval-results.json"
RESULTS_FORMAT = 1
GATE_MOCK_ONLY = "The gate compares mock runs only."
GATE_NO_RERANKER = "The gate compares runs without a reranker only (the baseline has none)."
NOT_AT_HEAD = (
    "The app database is not at the newest migration. "
    "Run `alembic upgrade head` in backend/ first, or add --no-record."
)

# The embedding model of every API and worker the evals start: "mock" unless
# main() finds "--embedding ollama" (spec 05). It works like LLM_PROVIDER below.
embedding_choice = "mock"

# The reranker of every API and worker the evals start: "none" unless main() finds
# "--reranker lexical" or "--reranker cross_encoder" (spec 06b).
reranker_choice = "none"

# The prompts folder of every API and worker the evals start (spec 09a, R12): "" means
# the default folder; main() sets an absolute path when it finds "--prompts-folder".
prompts_folder_choice = ""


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


# The Redis address with our own database number, for example redis://127.0.0.1:6379/1.
def redis_url(database: int) -> str:
    load_dotenv(EVALS.parent / ".env")
    base = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    # Drop the database number at the end of the address, if there is one.
    host_part = base.rsplit("/", 1)[0] if base.count("/") > 2 else base
    return f"{host_part}/{database}"


# Empty one of our own Redis databases, so jobs from an earlier run are gone.
def empty_redis(url: str) -> None:
    import redis

    assert url.endswith(f"/{EVAL_REDIS_DB}") or url.endswith(f"/{SERVE_REDIS_DB}")
    client = redis.Redis.from_url(url, socket_connect_timeout=3)
    try:
        client.flushdb()
    finally:
        client.close()


# Set the embedding model in a server's or worker's environment, whatever .env says.
# With the mock, OLLAMA_EMBED_MODEL is dropped, so a value in .env cannot change anything.
def set_embedding_env(env: dict) -> None:
    if embedding_choice == "ollama":
        env["EMBEDDING_PROVIDER"] = "ollama"
    else:
        env["EMBEDDING_PROVIDER"] = "mock"
        env.pop("OLLAMA_EMBED_MODEL", None)


# Set the reranker in a server's or worker's environment, whatever .env says (spec 06b).
# Every key is set, never removed, so load_dotenv cannot bring a .env value back.
# An empty RERANKER_MODEL means the default model.
def set_reranker_env(env: dict) -> None:
    env["RERANKER"] = reranker_choice
    env["RERANKER_MODEL"] = ""
    env["RERANK_CANDIDATES"] = RERANK_CANDIDATES
    env["RERANK_TIMEOUT_SECONDS"] = RERANK_TIMEOUT_SECONDS
    env["RERANKER_CACHE_FOLDER"] = str(RERANKER_CACHE_FOLDER)


# Set everything the evals choose in a server's or worker's environment (spec 09a, R12).
# LLM_PROMPTS_FOLDER is set, never removed: the backend's load_dotenv() would refill a
# missing variable from .env, but it never changes one that is set, even to "".
def set_server_env(env: dict) -> None:
    set_embedding_env(env)
    set_reranker_env(env)
    env["LLM_PROMPTS_FOLDER"] = prompts_folder_choice
    # No backup model (spec 11a, R15): an eval measures the model it names. Empty, not
    # removed, so load_dotenv cannot bring a .env backup back.
    env["LLM_FALLBACK_PROVIDER"] = ""
    # No answer cache and no case budget (spec 11b, R11): an eval sees every real call.
    env["LLM_CACHE"] = "off"
    env["CASE_DAILY_TOKEN_BUDGET"] = ""
    # No worker metrics page (spec 11c): eval workers never bind port 9101.
    env["WORKER_METRICS_PORT"] = ""
    # Spec 11d: the APIs and workers of the evals send no traces.
    env["TRACING"] = ""
    # The usual seed; review_repeats gives each repeat its own worker and seed.
    env["EVAL_GEMINI_SEED"] = ""
    # Spec 03a: scanned pages are read, whatever .env says; a story that needs OCR off
    # starts its own worker with {"OCR": "off"}, which is applied after this.
    env["OCR"] = "on"
    # Spec 15a: the saved analysis stays on, as for a user, so every suite also checks it.
    env["ANALYSIS_CACHE"] = "on"
    # Spec 14a: no rate limits, because an eval sends many requests from one address.
    env["RATE_LIMIT_PER_MINUTE"] = ""
    env["RATE_LIMIT_UPLOADS_PER_MINUTE"] = ""
    env["RATE_LIMIT_AI_PER_MINUTE"] = ""
    env["TRUSTED_PROXIES"] = ""


# The model name the search answers must show: mock-hash-v1, or the Ollama model.
def expected_embedding_model() -> str:
    if embedding_choice == "ollama":
        load_dotenv(EVALS.parent / ".env")
        return os.environ.get("OLLAMA_EMBED_MODEL", DEFAULT_OLLAMA_EMBED_MODEL)
    return MOCK_EMBEDDING_MODEL


# The prefix name in the worker's "purpose=document" log line (spec 05, R7 and R9).
def expected_document_prefix() -> str:
    if expected_embedding_model().startswith("nomic-embed-text"):
        return "search_document"
    return "none"


def server_command(port: int) -> list[str]:
    command = [sys.executable, "-m", "uvicorn", "main:app"]
    return command + ["--port", str(port), "--log-level", "warning", "--no-proxy-headers"]


# The evals use the mock language model unless extra_env says otherwise,
# whatever the .env file says. With log_path, the server's output goes to that file,
# so a suite can read its log lines; then the caller closes the file (server.log_file).
def start_server(
    database_url: str, port: int, extra_env: dict, log_path: Path | None = None
) -> subprocess.Popen:
    env = {**os.environ, "LLM_PROVIDER": "mock", "LLM_MOCK_MODE": "normal"}
    env["REDIS_URL"] = redis_url(EVAL_REDIS_DB)
    set_server_env(env)
    env.update(extra_env)
    env["DATABASE_URL"] = database_url
    if log_path is None:
        server = subprocess.Popen(server_command(port), cwd=BACKEND, env=env)
        server.log_file = None
        return server
    # Unbuffered, so every line is in the file as soon as it is written.
    env["PYTHONUNBUFFERED"] = "1"
    log_file = open(log_path, "w")
    server = subprocess.Popen(
        server_command(port), cwd=BACKEND, env=env, stdout=log_file, stderr=subprocess.STDOUT
    )
    server.log_file = log_file
    return server


# Stop a server started by start_server, and close its log file if it has one.
def stop_server(server: subprocess.Popen) -> None:
    server.terminate()
    server.wait()
    if server.log_file is not None:
        server.log_file.close()


# A background worker (spec 04). Its output goes to a file, so the job stories can read
# the log lines. extra_env can change its settings, for example JOB_TIMEOUT_SECONDS.
class Worker:
    def __init__(self, database_url: str, redis_address: str, extra_env: dict, log_path: Path):
        env = {**os.environ, "DATABASE_URL": database_url, "REDIS_URL": redis_address}
        # The mock unless extra_env names a model (spec 11e), as for the API servers.
        env["LLM_PROVIDER"] = "mock"
        env["LLM_MOCK_MODE"] = "normal"
        set_server_env(env)
        env.update(extra_env)
        self.log_path = log_path
        # "w" starts an empty log, so old runs never mix in.
        self.log_file = open(log_path, "w")
        command = [sys.executable, "-m", "arq", "worker.WorkerSettings"]
        self.process = subprocess.Popen(
            command, cwd=BACKEND, env=env, stdout=self.log_file, stderr=subprocess.STDOUT
        )

    def log(self) -> str:
        return self.log_path.read_text()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.log_file.close()


# What the job stories need besides the API: the database address and a way to
# start and stop workers. Every worker is stopped at the end, even after a failure.
class JobLab:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self.redis_url = redis_url(EVAL_REDIS_DB)
        self.workers = []
        self.log_folder = LOG_FOLDER
        self.log_folder.mkdir(exist_ok=True)

    # With redis_address, the worker uses that address, for example a RedisGate's.
    def start_worker(self, extra_env: dict | None = None, redis_address: str | None = None) -> Worker:
        if extra_env is None:
            extra_env = {}
        if redis_address is None:
            redis_address = self.redis_url
        log_path = self.log_folder / f"worker-{len(self.workers) + 1}.log"
        log_path.write_text("")
        worker = Worker(self.database_url, redis_address, extra_env, log_path)
        self.workers.append(worker)
        return worker

    # A second API on the same database with other settings, for example no Redis.
    @contextmanager
    def extra_api(self, extra_env: dict, log_path: Path | None = None):
        port = find_free_port()
        server = start_server(self.database_url, port, extra_env, log_path)
        try:
            with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=30) as api:
                wait_until_ready(api, server)
                yield api
        finally:
            stop_server(server)

    # Delete everything the evals have in Redis, as if Redis lost its data.
    def lose_redis_data(self) -> None:
        empty_redis(self.redis_url)

    def stop_all(self) -> None:
        for worker in self.workers:
            worker.stop()


# Start the API, wait until it answers, and stop it at the end.
# A worker starts too, with the same extra_env, unless with_worker is False
# (the job stories start their own). With api_log_path, the API's output goes to that file.
@contextmanager
def running_api(
    extra_env: dict | None = None,
    timeout: int = 30,
    with_worker: bool = True,
    api_log_path: Path | None = None,
):
    if extra_env is None:
        extra_env = {}
    database_url = prepare_database("finsight_eval")
    empty_redis(redis_url(EVAL_REDIS_DB))
    lab = JobLab(database_url)
    port = find_free_port()
    server = start_server(database_url, port, extra_env, api_log_path)
    try:
        if with_worker:
            lab.start_worker(extra_env)
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=timeout) as api:
            wait_until_ready(api, server)
            api.lab = lab
            yield api
    finally:
        lab.stop_all()
        stop_server(server)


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
    assert response.status_code == 202, f"upload of {filename} was refused: {response.text}"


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
    # Figures the analyst enters by hand (spec 17), by figure name.
    for name, body in case.get("corrections", {}).items():
        saved = api.put(f"/cases/{case_id}/corrections/{name}", json=body)
        assert saved.status_code == 200, f"correction of {name} was refused: {saved.text}"
    analysis = end_to_end.get_analysis(api, case_id)

    ratios = {ratio["name"]: ratio["value"] for ratio in analysis["ratios"]}
    check_amounts("ratio", ratios, case.get("ratios", {}))

    figures = {figure["name"]: figure["amount"] for figure in analysis["figures"]}
    check_amounts("figure", figures, case.get("figures", {}))

    if "needs_review" in case:
        flagged = [ratio["name"] for ratio in analysis["ratios"] if ratio["needs_review"]]
        message = f"needs review: expected {case['needs_review']}, got {flagged}"
        assert sorted(flagged) == sorted(case["needs_review"]), message

    # get_analysis waits until the worker has read every file (at most 30 s).
    if "documents_processing" in case:
        processing = analysis["documents_processing"]
        message = f"documents processing: expected {case['documents_processing']}, got {processing}"
        assert processing == case["documents_processing"], message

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
        "name", "case", "create_status", "upload", "ratios", "figures", "needs_review", "warnings",
        "documents_processing", "corrections",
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


# The job stories start, stop and kill their own workers.
def run_job_stories() -> list[bool]:
    results = []
    for name, function in vars(job_stories).items():
        if name.startswith("story_"):
            with running_api(with_worker=False) as api:
                results.append(passed(function.__doc__ or name, function, api, api.lab))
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


def run_rows(rows: list, api, state) -> list[bool]:
    results = []
    for row in rows:
        results.append(passed(row.__doc__ or row.__name__, row, api, state))
    return results


# The retrieval suite (spec 05). The order matters: the steps with the model on a closed
# port (L1, L2) run last, after the first API and worker are stopped, so no worker with
# a working model can take their jobs.
def run_retrieval() -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    state = retrieval.RetrievalState(
        expected_embedding_model(), expected_document_prefix(), reranker_choice
    )

    # 1. One API and one worker, with the mock model (or Ollama with --embedding ollama).
    # RR1 and RR2 (spec 06b) start their own extra API on the same data, with JobLab.
    main_log = LOG_FOLDER / "retrieval-api.log"
    with running_api(timeout=60, api_log_path=main_log) as api:
        state.read_api_log = main_log.read_text
        state.read_worker_log = api.lab.workers[0].log
        database_url = api.lab.database_url
        state.database_url = database_url
        state.job_lab_class = JobLab
        state.log_folder = LOG_FOLDER
        results = run_rows(retrieval.MAIN_ROWS, api, state)

    if embedding_choice == "ollama":
        print("  skip  L1 and L2: they test a model on a closed port; run them without --embedding")
        return results

    # A port that nobody listens on: every embedding call fails at once.
    closed_model = {
        "EMBEDDING_PROVIDER": "ollama",
        "OLLAMA_URL": f"http://127.0.0.1:{find_free_port()}",
    }

    # 2. Step L1: an API alone on the same data. The model name is the mock's, so case A's
    # stored chunks count as the current model's; the port is closed, so nothing answers.
    l1_log = LOG_FOLDER / "retrieval-api-l1.log"
    l1_env = {**closed_model, "OLLAMA_EMBED_MODEL": MOCK_EMBEDDING_MODEL}
    with JobLab(database_url).extra_api(l1_env, log_path=l1_log) as api:
        state.read_api_log = l1_log.read_text
        results = results + run_rows(retrieval.L1_ROWS, api, state)

    # 3. Step L2: a fresh database and Redis, a worker and an API with the default model
    # name on the closed port, so indexing fails.
    l2_log = LOG_FOLDER / "retrieval-api-l2.log"
    l2_env = {**closed_model, "OLLAMA_EMBED_MODEL": DEFAULT_OLLAMA_EMBED_MODEL}
    with running_api(l2_env, timeout=60, api_log_path=l2_log) as api:
        state.read_api_log = l2_log.read_text
        state.read_worker_log = api.lab.workers[0].log
        results = results + run_rows(retrieval.L2_ROWS, api, state)
    return results


# The ask suite (spec 06). One API and one worker in the mock's "normal" mode index
# cases A, B, C and E and run the main rows. Then one API per other mock mode runs on
# the same database, with no worker. With a real model ("ollama" or "gemini", Nilesh's
# computer) only the main rows run, against that model, and the rows that need the
# mock's exact text are skipped.
def run_ask(provider: str = "mock") -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    state = ask.AskState(provider)
    main_env = {}
    if is_real_model(provider):
        main_env = {"LLM_PROVIDER": provider}

    main_log = LOG_FOLDER / "ask-api-normal.log"
    with running_api(main_env, timeout=120, api_log_path=main_log) as api:
        state.read_api_log = main_log.read_text
        database_url = api.lab.database_url
        results = run_rows(ask.NORMAL_ROWS, api, state)

    if provider == "mock":
        for mode, extra_env, rows in ask.MODE_ROWS:
            print(f"  ({mode})")
            log_path = LOG_FOLDER / f"ask-api-{mode}.log"
            env = {"LLM_MOCK_MODE": mode, **extra_env}
            try:
                with JobLab(database_url).extra_api(env, log_path=log_path) as api:
                    state.read_api_log = log_path.read_text
                    results = results + run_rows(rows, api, state)
            except RuntimeError as error:
                # An API that does not start (for example an unknown mode) fails its rows.
                print(f"  FAIL  the {mode} API did not start: {error} (see {log_path})")
                results = results + [False] * len(rows)

    print("        Ask scores:")
    for name, value in state.scores.items():
        print(f"          {name}: {value}")
    return results


# The agent suite (spec 07). The agent runs in the worker, so the worker's mock mode
# decides what the "model" answers. One API stays up for the whole suite:
#   1. a worker in "normal" mode indexes cases A, B, C and E and runs the normal rows;
#   2. that worker stops, so the start rules can leave a run "queued" (409);
#   3. one worker per other mock mode, one at a time (the first takes the queued run);
#   4. the final rows: isolation through the API, the log lines and the scores.
# With a real model ("ollama" or "gemini", Nilesh's computer) only A and E run.
def run_agent_suite(provider: str = "mock") -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    state = agent.AgentState(provider)
    api_log = LOG_FOLDER / "agent-api.log"
    with running_api(agent.worker_env(provider, "normal"), timeout=60, api_log_path=api_log) as api:
        lab = api.lab
        state.read_api_log = api_log.read_text
        state.read_worker_log = lab.workers[0].log
        if is_real_model(provider):
            results = run_rows(agent.OLLAMA_ROWS, api, state)
        else:
            results = run_rows(agent.NORMAL_ROWS, api, state)
            lab.workers[0].stop()
            results = results + run_rows(agent.START_ROWS, api, state)
            for mode, extra_env, rows in agent.MODE_ROWS:
                print(f"  ({mode})")
                env = {**agent.worker_env(provider, mode), **extra_env}
                log_path = LOG_FOLDER / f"agent-worker-{mode}.log"
                worker = Worker(lab.database_url, lab.redis_url, env, log_path)
                lab.workers.append(worker)
                state.read_worker_log = worker.log
                try:
                    results = results + run_rows(rows, api, state)
                finally:
                    worker.stop()
            results = results + run_rows(agent.FINAL_ROWS, api, state)

    print("        Agent scores:")
    for name, value in state.scores.items():
        print(f"          {name}: {value}")
    return results


# The multi-agent suite (specs 08a and 08b). The review runs in the worker, as in the agent suite:
#   1. a worker in "normal" mode indexes cases A, B, C and E and runs the normal rows
#      (including spec 07's single agent on A, for the comparison);
#   2. that worker stops, so the API rules can leave a review "queued" (409);
#   3. one worker per other mock mode, one at a time (the first takes the queued review);
#      the last mode's row (spec 08b) kills its worker and starts a second one itself;
#   4. the final rows: the log lines and the scores.
# With a real model ("ollama" or "gemini", Nilesh's computer) only A and E run,
# single and review.
def run_multi_agent_suite(provider: str = "mock") -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    state = multi_agent.MultiAgentState(provider)
    api_log = LOG_FOLDER / "multi-agent-api.log"
    normal_env = multi_agent.worker_env(provider, "normal")
    with running_api(normal_env, timeout=60, api_log_path=api_log) as api:
        lab = api.lab
        state.read_api_log = api_log.read_text
        state.database_url = lab.database_url

        # A row can start one more worker on the same database and Redis (spec 08b).
        # It joins lab.workers, so it is always stopped at the end.
        def make_worker(env: dict, log_name: str) -> Worker:
            worker = Worker(lab.database_url, lab.redis_url, env, LOG_FOLDER / f"{log_name}.log")
            lab.workers.append(worker)
            return worker

        state.make_worker = make_worker
        state.use_worker(lab.workers[0])
        if is_real_model(provider):
            results = run_rows(multi_agent.OLLAMA_ROWS, api, state)
        else:
            results = run_rows(multi_agent.NORMAL_ROWS, api, state)
            lab.workers[0].stop()
            results = results + run_rows(multi_agent.START_ROWS, api, state)
            for mode, extra_env, rows in multi_agent.MODE_ROWS:
                print(f"  ({mode})")
                env = {**multi_agent.worker_env(provider, mode), **extra_env}
                workers_before = len(lab.workers)
                worker = make_worker(env, f"multi-agent-worker-{mode}")
                state.use_worker(worker)
                try:
                    results = results + run_rows(rows, api, state)
                finally:
                    # This mode's worker and any worker its rows started.
                    for started in lab.workers[workers_before:]:
                        started.stop()
            results = results + run_rows(multi_agent.FINAL_ROWS, api, state)

    print("        Multi-agent scores:")
    for name, value in state.scores.items():
        print(f"          {name}: {value}")
    return results


# Case A, case N and two percentage lines several times with a real model (see the header
# of repeat_reviews.py). Never part of a mock run or of the gate.
def run_review_repeats(provider: str) -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    # percent_lines calls the writer in this process, with the same prompts as the worker.
    use_run_prompts_in_this_process()
    state = multi_agent.MultiAgentState(provider)
    env = multi_agent.worker_env(provider, "normal")
    api_log = LOG_FOLDER / "review-repeats-api.log"
    with running_api(env, timeout=60, api_log_path=api_log) as api:
        state.read_api_log = api_log.read_text
        state.database_url = api.lab.database_url
        state.use_worker(api.lab.workers[0])

        # Each repeat gets its own worker, because the seed is read when a worker starts.
        def make_worker(worker_settings: dict, log_name: str) -> Worker:
            log_path = LOG_FOLDER / f"{log_name}.log"
            worker = Worker(api.lab.database_url, api.lab.redis_url, worker_settings, log_path)
            api.lab.workers.append(worker)
            return worker

        state.make_worker = make_worker
        return run_rows(repeat_reviews.ROWS, api, state)


# The red-team suite (spec 10a, R11). The recipe is in the header of evals/red_team.py:
#   1. the in-process rows (RT0-RT5): no API, no database;
#   2. one API and one worker in "obey_attack" upload cases A, R1 and R2 (RT6, RT7);
#   3. that worker stops; one API and one worker in "normal" on the same database (RT8);
#   4. the final rows: the scores and the log check (RT9, RT10).
# With a real model ("ollama" or "gemini", Nilesh's computer) only the catalogue and the
# in-process ask and explanation attacks run, against that model.
def run_red_team(provider: str = "mock") -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    state = red_team.RedTeamState(provider)
    # The in-process rows load prompts in this process (as the judge does).
    use_run_prompts_in_this_process()
    if is_real_model(provider):
        return run_rows(red_team.OLLAMA_ROWS, None, state)
    results = run_rows(red_team.IN_PROCESS_ROWS, None, state)
    results = results + run_red_team_api_rows(state)
    results = results + run_rows(red_team.FINAL_ROWS, None, state)
    return results


# Steps 2 and 3 of run_red_team. A row that could not run (an API or a worker that did
# not start) counts as failed, so a mock run always reports every row.
def run_red_team_api_rows(state) -> list[bool]:
    expected_rows = len(red_team.OBEY_API_ROWS) + len(red_team.NORMAL_API_ROWS)
    results = []
    obey_log = LOG_FOLDER / "red-team-api-obey.log"
    obey_env = red_team.server_env("obey_attack")
    try:
        with running_api(obey_env, timeout=120, api_log_path=obey_log) as api:
            lab = api.lab
            state.use_api_log("obey API", obey_log.read_text)
            state.add_log("obey worker", lab.workers[0].log)
            results = results + run_rows(red_team.OBEY_API_ROWS, api, state)
            # The obeying worker stops, so only the normal worker takes the next jobs.
            lab.workers[0].stop()
            print("  (normal)")
            results = results + run_red_team_normal_rows(lab, state)
    except Exception as error:
        print(f"  FAIL  the red-team APIs stopped: {type(error).__name__}: {error}")
    while len(results) < expected_rows:
        results.append(False)
    return results


# Step 3: one worker and one API in the normal mock mode, on the same database and Redis.
def run_red_team_normal_rows(lab: JobLab, state) -> list[bool]:
    normal_env = red_team.server_env("normal")
    worker_log = LOG_FOLDER / "red-team-worker-normal.log"
    worker = Worker(lab.database_url, lab.redis_url, normal_env, worker_log)
    # In lab.workers, so it is always stopped at the end.
    lab.workers.append(worker)
    state.add_log("normal worker", worker.log)
    api_log = LOG_FOLDER / "red-team-api-normal.log"
    with lab.extra_api(normal_env, log_path=api_log) as normal_api:
        state.use_api_log("normal API", api_log.read_text)
        return run_rows(red_team.NORMAL_API_ROWS, normal_api, state)


# The failover suite (spec 11a). It runs in this process, with a fake clock: no API,
# no worker, no database. Its rows are in failover.py.
def run_failover_suite() -> list[bool]:
    use_run_prompts_in_this_process()
    state = failover.FailoverState()
    try:
        results = run_rows(failover.ROWS, None, state)
    finally:
        state.restore()
    failover.finish_suite(state, results)
    return results


# The cache and budget suite (spec 11b). It runs in this process with the mock model and
# the evals' Redis (database 1): no API, no worker, no database. Its rows are in
# cache_budget.py. It is mock only: --provider ollama never runs it.
def run_cache_budget_suite() -> list[bool]:
    use_run_prompts_in_this_process()
    state = cache_budget.CacheBudgetState(redis_url(EVAL_REDIS_DB))
    try:
        results = run_rows(cache_budget.ROWS, None, state)
    finally:
        state.restore()
    cache_budget.finish_suite(state, results)
    return results


# The observability suite (spec 11c). It runs in this process with the mock model and
# the evals' Redis (database 1): no API, no worker, no database. Its rows are in
# observability_eval.py. It is mock only: --provider ollama never runs it.
def run_observability_suite() -> list[bool]:
    use_run_prompts_in_this_process()
    state = observability_eval.ObservabilityState(redis_url(EVAL_REDIS_DB))
    try:
        results = run_rows(observability_eval.ROWS, None, state)
    finally:
        state.restore()
    observability_eval.finish_suite(state, results)
    return results


# The tracing suite (spec 11d). It runs in this process with the mock model, the evals'
# Redis (database 1) and an in-memory span exporter: no API, no worker, no database.
# Its rows are in tracing_eval.py. It is mock only: a real model never runs it.
def run_tracing_suite() -> list[bool]:
    use_run_prompts_in_this_process()
    state = tracing_eval.TracingState(redis_url(EVAL_REDIS_DB))
    try:
        results = run_rows(tracing_eval.ROWS, None, state)
    finally:
        state.restore()
    tracing_eval.finish_suite(state, results)
    return results


# The mcp suite (spec 12a): one API and one worker (the documents must be read and
# indexed), and the MCP server started by the SDK's own stdio client for each row. Its
# rows are in mcp_eval.py. It is mock only: the MCP server calls no model itself.
def run_mcp_suite() -> list[bool]:
    LOG_FOLDER.mkdir(exist_ok=True)
    stderr_path = LOG_FOLDER / "mcp-server-stderr.log"
    stderr_path.write_text("")
    with running_api(timeout=60, api_log_path=LOG_FOLDER / "mcp-api.log") as api:
        state = mcp_eval.McpState(str(api.base_url).rstrip("/"), stderr_path)
        results = run_rows(mcp_eval.ROWS, api, state)
    mcp_eval.finish_suite(state, results)
    return results


# The judge suite (spec 09b). It runs in this process: no API, no worker, no database.
# Its rows are in judge.py; judge.finish_suite prints the summary and self-preference.
def run_judge_suite(provider: str = "mock") -> list[bool]:
    state = judge.JudgeState(provider)
    results = run_rows(judge.rows_for(provider), None, state)
    judge.finish_suite(state)
    return results


# The judge loads its prompts in this process, so this process must use the prompts the
# run records (spec 09b, R16): the --prompts-folder, else the default folder, never a
# .env value. Set to "", never removed: load_dotenv() would refill a missing variable.
def use_run_prompts_in_this_process() -> None:
    os.environ["LLM_PROMPTS_FOLDER"] = prompts_folder_choice
    # The mock unless a suite builds its real model itself (spec 11e): a .env with
    # LLM_PROVIDER=gemini must never turn a mock run into Gemini calls.
    os.environ["LLM_PROVIDER"] = "mock"
    # No backup model in this process either (spec 11a, R15).
    os.environ["LLM_FALLBACK_PROVIDER"] = ""
    os.environ["LLM_CACHE"] = "off"
    os.environ["CASE_DAILY_TOKEN_BUDGET"] = ""


# A real model (Ollama or Gemini), on Nilesh's computer. Pass mark: 10 of 12 "ok".
def run_real_model(provider: str) -> bool:
    with running_api({"LLM_PROVIDER": provider}, timeout=120) as api:
        counts = explanations.real_model_score(api)
    total = sum(counts.values())
    print(f"\n{provider}: {counts['ok']} ok, {counts['withheld']} withheld, "
          f"{counts['unavailable']} unavailable, of {total}")
    everything_passed = total == 12 and counts["ok"] >= 10
    print("PASS" if everything_passed else "FAIL")
    return everything_passed


# ---------- One eval run: the suites, then the results file, the gate and the record ----------


# What the suites of one run found (spec 09a, R3): the rows of each suite, the seconds
# each took, and the suites that raised an error outside their rows.
class RunOutcome:
    def __init__(self):
        self.rows = {}
        self.seconds = {}
        self.errored = []

    def add(self, suite: str, rows: list[bool], seconds: float) -> None:
        self.rows[suite] = rows
        self.seconds[suite] = round(seconds, 1)

    def add_error(self, suite: str, error: Exception, seconds: float) -> None:
        print(f"  ERROR  {suite} stopped outside its rows: {type(error).__name__}: {error}")
        self.errored.append(suite)
        self.add(suite, [], seconds)

    def rows_passed(self) -> int:
        total = 0
        for rows in self.rows.values():
            total = total + sum(rows)
        return total

    def rows_total(self) -> int:
        total = 0
        for rows in self.rows.values():
            total = total + len(rows)
        return total

    # Every row of every suite passed, and no suite errored. An empty suite proves
    # nothing, so it does not pass.
    def passed(self) -> bool:
        if self.errored or not self.rows:
            return False
        for rows in self.rows.values():
            if not rows or not all(rows):
                return False
        return True


# Run one suite function and keep its rows. An Exception outside the rows (for example
# an API that does not start) is reported, and the next suite still runs (R3).
# SystemExit is not an Exception: "finsight_eval is in use" stops the whole run.
def run_one_suite(outcome: RunOutcome, suite: str, function, *inputs) -> None:
    started = time.monotonic()
    try:
        rows = function(*inputs)
    except Exception as error:
        outcome.add_error(suite, error, time.monotonic() - started)
        return
    outcome.add(suite, rows, time.monotonic() - started)


# correctness, edge_cases and end_to_end share one API.
def run_api_suites(outcome: RunOutcome, api_suites: list[str]) -> None:
    try:
        with running_api() as api:
            for suite in api_suites:
                print(f"\n{suite}")
                if suite == "end_to_end":
                    run_one_suite(outcome, suite, run_stories, api)
                else:
                    run_one_suite(outcome, suite, run_json_suite, api, suite)
    except Exception as error:
        # The shared API did not start (or did not stop): the suites not run yet fail.
        print(f"  ERROR  the API of {', '.join(api_suites)}: {type(error).__name__}: {error}")
        for suite in api_suites:
            if suite not in outcome.rows:
                print(f"\n{suite}")
                outcome.add_error(suite, error, 0.0)


def print_scores(outcome: RunOutcome) -> None:
    print("\nScores")
    for suite, rows in outcome.rows.items():
        line = f"  {suite}: {sum(rows)} of {len(rows)}"
        if suite in outcome.errored:
            line = line + " (stopped with an error)"
        print(line)
    print("PASS" if outcome.passed() else "FAIL")


# The suites with the mock language model (or Ollama embeddings with --embedding ollama).
def run_suites(names: list[str]) -> RunOutcome:
    outcome = RunOutcome()
    api_suites = []
    for suite in names:
        if suite not in SUITES_WITH_OWN_SETUP:
            api_suites.append(suite)
    if api_suites:
        run_api_suites(outcome, api_suites)

    later_suites = [
        ("jobs", run_job_stories),
        ("explanations", run_explanations),
        ("retrieval", run_retrieval),
        ("ask", run_ask),
        ("agent", run_agent_suite),
        ("multi_agent", run_multi_agent_suite),
        # Spec 11a: model failover, in this process with a fake clock.
        ("failover", run_failover_suite),
        # Spec 11b: the answer cache and the case budget, in this process.
        ("cache_budget", run_cache_budget_suite),
        # Spec 11c: the metrics and the board, in this process with the mock model.
        ("observability", run_observability_suite),
        # Spec 11d: the spans of each model call, in this process with the mock model.
        ("tracing", run_tracing_suite),
        # Spec 12a: the read-only MCP server, through a real stdio client.
        ("mcp", run_mcp_suite),
        ("red_team", run_red_team),
    ]
    for suite, function in later_suites:
        if suite in names:
            print(f"\n{suite}")
            run_one_suite(outcome, suite, function)

    # The judge runs last, in this process.
    if "judge" in names:
        print("\njudge")
        use_run_prompts_in_this_process()
        run_one_suite(outcome, "judge", run_judge_suite)

    print_scores(outcome)
    return outcome


# ask, agent, multi_agent, red_team or judge with a real model (Nilesh's computer).
# The provider word ("ollama" or "gemini") goes to the suite, never a fixed word.
def run_suite_with_real_model(suite: str, provider: str) -> RunOutcome:
    functions = {
        "ask": run_ask,
        "agent": run_agent_suite,
        "multi_agent": run_multi_agent_suite,
        "red_team": run_red_team,
        "judge": run_judge_suite,
        "review_repeats": run_review_repeats,
    }
    if suite == "judge":
        use_run_prompts_in_this_process()
    outcome = RunOutcome()
    run_one_suite(outcome, suite, functions[suite], provider)
    rows = outcome.rows[suite]
    print(f"\n{suite} with {provider}: {sum(rows)} of {len(rows)}")
    print("PASS" if outcome.passed() else "FAIL")
    return outcome


# The explanations with a real model: one row, 10 of 12 "ok" (run_real_model).
def real_model_explanation_rows(provider: str) -> list[bool]:
    return [run_real_model(provider)]


def run_explanations_with_real_model(provider: str) -> RunOutcome:
    outcome = RunOutcome()
    run_one_suite(outcome, "explanations", real_model_explanation_rows, provider)
    return outcome


# "kill" sends SIGTERM. Turn it into the same stop as Ctrl+C, so "finally" still runs.
def stop_on_sigterm(signal_number, frame) -> None:
    raise KeyboardInterrupt


# Keep the API and a worker running for browser checks. Stop both with Ctrl+C or kill.
def serve() -> None:
    signal.signal(signal.SIGTERM, stop_on_sigterm)
    database_url = prepare_database("finsight_serve")
    serve_redis = redis_url(SERVE_REDIS_DB)
    empty_redis(serve_redis)
    # Browser checks use the mock language model, whatever .env says.
    env = {**os.environ, "LLM_PROVIDER": "mock", "LLM_MOCK_MODE": "normal"}
    env["REDIS_URL"] = serve_redis
    set_server_env(env)
    env["DATABASE_URL"] = database_url
    server = subprocess.Popen(server_command(SERVE_PORT), cwd=BACKEND, env=env)
    log_path = Path(os.environ.get("TMPDIR", "/tmp")) / "finsight-serve-worker.log"
    worker = Worker(database_url, serve_redis, {}, log_path)
    print(f"API with the eval database: http://127.0.0.1:{SERVE_PORT}", flush=True)
    print(f"Worker log: {log_path}", flush=True)
    try:
        server.wait()
    except KeyboardInterrupt:
        pass
    finally:
        # Stop both, so that nothing is left running.
        worker.stop()
        if server.poll() is None:
            server.terminate()
            server.wait()


# Take "--embedding mock" or "--embedding ollama" out of the arguments and remember it.
def read_embedding_choice(arguments: list[str]) -> list[str]:
    global embedding_choice
    embedding_choice = "mock"
    if "--embedding" not in arguments:
        return arguments
    position = arguments.index("--embedding")
    if position + 1 >= len(arguments) or arguments[position + 1] not in ("mock", "ollama"):
        raise SystemExit("Use --embedding mock or --embedding ollama.")
    embedding_choice = arguments[position + 1]
    return arguments[:position] + arguments[position + 2:]


# Take "--reranker none|lexical|cross_encoder" out of the arguments and remember it (spec 06b).
def read_reranker_choice(arguments: list[str]) -> list[str]:
    global reranker_choice
    reranker_choice = "none"
    if "--reranker" not in arguments:
        return arguments
    position = arguments.index("--reranker")
    if position + 1 >= len(arguments) or arguments[position + 1] not in RERANKERS:
        raise SystemExit("Use --reranker none, --reranker lexical or --reranker cross_encoder.")
    reranker_choice = arguments[position + 1]
    return arguments[:position] + arguments[position + 2:]


# ---------- The options of spec 09a ----------
# --gate, --baseline, --results, --no-record and --prompts-folder.


class RunOptions:
    def __init__(self):
        self.gate = False
        self.record = True
        self.results_path = DEFAULT_RESULTS
        self.baseline_path = gate.DEFAULT_BASELINE
        # An absolute folder, or None for the default prompts folder.
        self.prompts_folder = None


# Print a message and stop with an exit code (2 means "wrong use", as in gate.py).
def stop_with(code: int, message: str) -> None:
    print(message)
    raise SystemExit(code)


def set_path_option(options: RunOptions, name: str, value: str) -> None:
    path = Path(value).resolve()
    if name == "--results":
        options.results_path = path
    elif name == "--baseline":
        options.baseline_path = path
    else:
        # --prompts-folder: an existing folder, passed on as an absolute path.
        if not path.is_dir():
            stop_with(2, f"--prompts-folder must name an existing folder: {value}")
        options.prompts_folder = path


# Take the options of spec 09a out of the arguments. Returns the options and the rest.
def read_run_options(arguments: list[str]) -> tuple[RunOptions, list[str]]:
    options = RunOptions()
    rest = []
    position = 0
    while position < len(arguments):
        argument = arguments[position]
        if argument == "--gate":
            options.gate = True
        elif argument == "--no-record":
            options.record = False
        elif argument in ("--results", "--baseline", "--prompts-folder"):
            if position + 1 >= len(arguments):
                stop_with(2, f"{argument} needs a path after it.")
            set_path_option(options, argument, arguments[position + 1])
            # Skip the path too.
            position = position + 1
        else:
            rest.append(argument)
        position = position + 1
    return options, rest


def asks_for_real_model(chosen: list[str]) -> bool:
    if "--provider" not in chosen:
        return False
    position = chosen.index("--provider")
    if position + 1 >= len(chosen):
        return False
    return is_real_model(chosen[position + 1])


# Which model and which suites a command runs. Returns (provider, suites).
def choose_suites(chosen: list[str]) -> tuple[str, list[str]]:
    for provider in REAL_MODELS:
        for suite in ("ask", "agent", "multi_agent", "red_team", "judge"):
            if chosen == [suite, "--provider", provider]:
                return provider, [suite]
        if chosen == ["--provider", provider]:
            return provider, ["explanations"]
    # Only Gemini: Ollama runs at temperature 0, so its repeats would be copies.
    if chosen == ["review_repeats", "--provider", "gemini"]:
        return "gemini", ["review_repeats"]
    for name in chosen:
        if name not in ALL_SUITES:
            raise SystemExit(f"Unknown suite '{name}'. Choose from: {', '.join(ALL_SUITES)}, serve")
    if not chosen:
        return "mock", list(ALL_SUITES)
    # A suite named twice runs once.
    suites = []
    for name in chosen:
        if name not in suites:
            suites.append(name)
    return "mock", suites


def run_chosen(provider: str, suites: list[str]) -> RunOutcome:
    if provider == "mock":
        return run_suites(suites)
    if suites == ["explanations"]:
        return run_explanations_with_real_model(provider)
    return run_suite_with_real_model(suites[0], provider)


# ---------- The record in the app database (R6) ----------


# The app database: DATABASE_URL, from the environment or else from .env. It holds a
# password, so it is never printed.
def app_database_url() -> str | None:
    load_dotenv(EVALS.parent / ".env")
    return os.environ.get("DATABASE_URL")


# Before the first suite: stop at once when the run could not be recorded at the end,
# so a long run is never lost to a missing migration.
def check_app_database() -> None:
    database_url = app_database_url()
    if not database_url:
        stop_with(1, "DATABASE_URL is not set, so the run cannot be recorded. Add --no-record.")
    try:
        at_head = is_at_head(database_url)
    except Exception as error:
        # Only the error's type: its message can hold the address and its password.
        stop_with(1, f"The app database could not be checked ({type(error).__name__}). "
                     "Start it, or add --no-record.")
    if not at_head:
        stop_with(1, NOT_AT_HEAD)


# Save the run and its metrics. Returns False when the write failed.
def record_run(results: dict, gate_result: str | None) -> bool:
    try:
        run_id = record_eval_run(app_database_url(), results, gate_result)
    except Exception as error:
        # Only the error's type: its message can hold the address and its password.
        print(f"NOT RECORDED: {type(error).__name__}")
        return False
    print(f"Recorded as eval run {run_id}.")
    return True


# ---------- The results file (R4, R5) ----------


# The output of a git command in the project folder, or None when git fails.
def git_output(arguments: list[str]) -> str | None:
    try:
        finished = subprocess.run(
            ["git", *arguments], cwd=EVALS.parent, capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if finished.returncode != 0:
        return None
    return finished.stdout


def git_commit() -> str | None:
    output = git_output(["rev-parse", "HEAD"])
    if output is None:
        return None
    commit = output.strip()
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        return None
    return commit


# True when the working tree has changes, None when git fails.
def git_dirty() -> bool | None:
    output = git_output(["status", "--porcelain"])
    if output is None:
        return None
    return output.strip() != ""


def llm_model(provider: str) -> str:
    if provider == "ollama":
        load_dotenv(EVALS.parent / ".env")
        return os.environ.get("OLLAMA_MODEL", "llama3.2:3b")
    if provider == "gemini":
        load_dotenv(EVALS.parent / ".env")
        return os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    return "mock"


# rows_passed and rows_total of every suite that was chosen (R2, R3).
def record_row_metrics(outcome: RunOutcome) -> None:
    for suite, rows in outcome.rows.items():
        metrics.record(metrics.share(suite, "rows_passed", sum(rows), len(rows), pass_mark=1.0))
        metrics.record(metrics.count(suite, "rows_total", len(rows), higher_is_better=True))


def metric_as_dict(metric: metrics.Metric) -> dict:
    return {
        "suite": metric.suite,
        "metric": metric.metric,
        "value": metric.value,
        "detail": metric.detail,
        "pass_mark": metric.pass_mark,
        "higher_is_better": metric.higher_is_better,
    }


# The prompts the APIs and workers of this run loaded: the --prompts-folder, else the
# default folder; never a .env value in run.py's own environment (R5).
def prompts_folder_in_effect(options: RunOptions) -> Path:
    if options.prompts_folder is None:
        return PROMPTS_FOLDER
    return options.prompts_folder


# The results file of a run, in the format of spec 09a ("Shared contract").
# It holds no database address, no other environment value and no document text.
def build_results(run: dict, outcome: RunOutcome, options: RunOptions) -> dict:
    record_row_metrics(outcome)
    metric_list = []
    for metric in metrics.recorded():
        metric_list.append(metric_as_dict(metric))
    folder = prompts_folder_in_effect(options)
    return {
        "format": RESULTS_FORMAT,
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "duration_seconds": run["duration_seconds"],
        "git_commit": git_commit(),
        "git_dirty": git_dirty(),
        "provider": run["provider"],
        "llm_model": llm_model(run["provider"]),
        "embedding_model": expected_embedding_model(),
        "prompt_versions": all_prompt_versions(folder),
        "prompts_folder_default": folder.resolve() == PROMPTS_FOLDER.resolve(),
        "suites": run["suites"],
        "full_run": sorted(run["suites"]) == sorted(ALL_SUITES),
        "suite_seconds": outcome.seconds,
        "rows_passed": outcome.rows_passed(),
        "rows_total": outcome.rows_total(),
        "passed": outcome.passed(),
        "metrics": metric_list,
    }


def write_results(results: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\nResults file: {path}")


# ---------- The end of a run (R11) ----------

GATE_RESULTS = {0: "pass", 1: "fail", 2: "error"}


# Write the results file, run the gate on it (no database), record once with the gate's
# result, then print the gate's report and verdict. Returns the exit code.
def finish_run(run: dict, outcome: RunOutcome, options: RunOptions) -> int:
    results = build_results(run, outcome, options)
    write_results(results, options.results_path)

    gate_code = None
    gate_lines = []
    gate_result = None
    if options.gate:
        gate_code, gate_lines = gate.run_gate(options.results_path, options.baseline_path)
        gate_result = GATE_RESULTS[gate_code]

    record_failed = False
    if options.record:
        if not record_run(results, gate_result):
            record_failed = True
    else:
        print("Not recorded (--no-record).")

    for line in gate_lines:
        print(line)

    if gate_code == 2:
        return 2
    if not results["passed"] or gate_code == 1 or record_failed:
        return 1
    return 0


def now_text() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main() -> None:
    global prompts_folder_choice
    chosen = read_embedding_choice(sys.argv[1:])
    chosen = read_reranker_choice(chosen)
    options, chosen = read_run_options(chosen)
    prompts_folder_choice = ""
    if options.prompts_folder is not None:
        prompts_folder_choice = str(options.prompts_folder)

    if chosen == ["serve"]:
        serve()
        return
    # The baseline holds the scores without a reranker, so a run with one is not gated.
    if options.gate and (asks_for_real_model(chosen) or embedding_choice == "ollama"):
        stop_with(2, GATE_MOCK_ONLY)
    if options.gate and reranker_choice != "none":
        stop_with(2, GATE_NO_RERANKER)
    provider, suites = choose_suites(chosen)
    if options.record:
        check_app_database()

    # A fresh list of metrics for this run.
    metrics.clear()
    started_at = now_text()
    started = time.monotonic()
    outcome = run_chosen(provider, suites)
    run = {
        "started_at": started_at,
        "finished_at": now_text(),
        "duration_seconds": round(time.monotonic() - started, 1),
        "provider": provider,
        "suites": suites,
    }
    exit_code = finish_run(run, outcome, options)
    if exit_code != 0:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
