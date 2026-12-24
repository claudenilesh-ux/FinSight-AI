# Performance tests for FinSight running in Docker (spec 12c).
#
# Start the app in the smoke project first (docs/deployment.md), then:
#   python deploy/perf.py            # the full run, about 2 minutes
#   python deploy/perf.py --quick    # the smaller run CI uses
#
# It measures four things against budgets and ends with "perf: N of 4 within budget":
#   read     the case list, one case and its analysis, 10 users at once
#   search   hybrid search with five questions, 5 users at once
#   upload   the answer to uploads sent at once, and the time until all are read
# The model and the embeddings are the free mock ones, so the numbers measure
# FinSight's own code, the database and the queue, not a model.

import argparse
import asyncio
import sys
import time
from pathlib import Path

import httpx2

REPO = Path(__file__).resolve().parent.parent
SAMPLE = REPO / "samples" / "1-balance-sheet.pdf"
NEW_CASE = {
    "company_name": "Al Noor Foods LLC",
    "requested_amount": "250000",
    "currency": "AED",
    "loan_months": 36,
    "interest_rate": "8",
}
QUESTIONS = [
    "current assets",
    "cash and bank balances",
    "trade receivables",
    "total equity",
    "inventory",
]
SMOKE_WEB = "http://127.0.0.1:18080"
SMOKE_API = "http://127.0.0.1:18001"
REQUEST_TIMEOUT = 30
READY_SECONDS = 60
INDEXED_SECONDS = 120
UPLOADS_READY_SECONDS = 120

# The budgets (R7), in milliseconds. Loose on purpose: about 7 times the measured value.
READ_P95_BUDGET = 1500
SEARCH_P95_BUDGET = 1500
UPLOAD_ANSWER_P95_BUDGET = 2000


class Sizes:
    def __init__(self, quick: bool):
        if quick:
            self.read_requests = 90
            self.single_user_requests = 5
            self.search_requests = 30
            self.uploads = 4
        else:
            self.read_requests = 300
            self.single_user_requests = 10
            self.search_requests = 100
            self.uploads = 10
        self.read_users = 10
        self.search_users = 5


class Options:
    def __init__(self, project: str, web: str, api: str, sizes: Sizes):
        self.project = project
        self.web = web.rstrip("/")
        self.api = api.rstrip("/")
        self.sizes = sizes


def read_options(arguments: list[str]) -> Options:
    parser = argparse.ArgumentParser(description="Performance tests for FinSight in Docker.")
    parser.add_argument("--project", default="finsight-smoke")
    parser.add_argument("--web", default=SMOKE_WEB)
    parser.add_argument("--api", default=SMOKE_API)
    parser.add_argument("--quick", action="store_true", help="the smaller run CI uses")
    parser.add_argument("--mine", action="store_true", help="allow your own app and its data")
    parsed = parser.parse_args(arguments)
    # The script adds cases to the app it loads, so without --mine it only loads the
    # smoke project, by its name and by its addresses (PR review, 2026-12-24).
    if not parsed.mine:
        if parsed.project == "finsight":
            print("Refused: the project 'finsight' is the developer's own. Use --mine to allow it.")
            raise SystemExit(2)
        if parsed.web.rstrip("/") != SMOKE_WEB or parsed.api.rstrip("/") != SMOKE_API:
            print("Refused: only the smoke project's addresses are loaded without --mine.")
            raise SystemExit(2)
    return Options(parsed.project, parsed.web, parsed.api, Sizes(parsed.quick))


# ---------- Numbers ----------


# Nearest-rank percentile: the value at 1-based rank (p * N + 99) // 100 of the sorted list.
def percentile(times: list[float], p: int):
    if len(times) == 0:
        return None
    ordered = sorted(times)
    rank = (p * len(ordered) + 99) // 100
    return ordered[rank - 1]


def shown(value) -> str:
    if value is None:
        return "-"
    return f"{value:.0f}"


class ScenarioResult:
    def __init__(self, name: str):
        self.name = name
        self.times_ms = []  # answered requests only
        self.errors = 0  # not 2xx, no answer, or a timeout
        self.seconds = 0.0  # wall-clock time of the scenario

    def count(self) -> int:
        return len(self.times_ms) + self.errors


def report_line(result: ScenarioResult) -> str:
    rate = 0.0
    if result.seconds > 0:
        rate = result.count() / result.seconds
    return (
        f"{result.name}: count {result.count()}, errors {result.errors}, "
        f"p50 {shown(percentile(result.times_ms, 50))} ms, "
        f"p95 {shown(percentile(result.times_ms, 95))} ms, "
        f"max {shown(max(result.times_ms, default=None))} ms, {rate:.1f} req/s"
    )


def within_budget(p95, errors: int, budget_ms: int) -> bool:
    if errors > 0:
        return False
    if p95 is None:
        return False
    return p95 <= budget_ms


# ---------- Requests ----------


# Sends one request and records its time, or an error. Gives the answer, or None.
async def timed(client, result: ScenarioResult, method: str, address: str, **arguments):
    started = time.perf_counter()
    try:
        response = await client.request(method, address, **arguments)
    except httpx2.HTTPError:
        result.errors = result.errors + 1
        return None
    elapsed_ms = (time.perf_counter() - started) * 1000
    if response.status_code < 200 or response.status_code >= 300:
        result.errors = result.errors + 1
        return response
    result.times_ms.append(elapsed_ms)
    return response


# Runs the given addresses with a number of users working at the same time.
async def run_with_users(client, result: ScenarioResult, addresses: list[str], users: int):
    queue = asyncio.Queue()
    for address in addresses:
        queue.put_nowait(address)

    async def one_user():
        while not queue.empty():
            address = queue.get_nowait()
            await timed(client, result, "GET", address)

    started = time.perf_counter()
    workers = []
    for number in range(users):
        workers.append(one_user())
    await asyncio.gather(*workers)
    result.seconds = time.perf_counter() - started


# ---------- Setup (R2) ----------


async def create_case(client, options: Options) -> str:
    response = await client.post(f"{options.web}/api/cases", json=NEW_CASE)
    if response.status_code != 201:
        raise AssertionError(f"creating a case answered {response.status_code}")
    return response.json()["id"]


async def upload_sample(client, options: Options, case_id: str):
    files = {"file": (SAMPLE.name, SAMPLE.read_bytes(), "application/pdf")}
    return await client.post(f"{options.web}/api/cases/{case_id}/documents", files=files)


async def wait_for_field(client, options: Options, case_id: str, field: str, wanted: str, seconds: int):
    deadline = time.monotonic() + seconds
    while True:
        documents = (await client.get(f"{options.web}/api/cases/{case_id}/documents")).json()
        value = documents[0][field]
        if value == wanted:
            return
        if value == "failed":
            raise AssertionError(f"the sample's {field} is failed")
        if time.monotonic() > deadline:
            raise AssertionError(f"the sample's {field} is {value} after {seconds} s")
        await asyncio.sleep(0.5)


def find_ratio(analysis: dict, name: str) -> dict:
    for ratio in analysis["ratios"]:
        if ratio["name"] == name:
            return ratio
    raise AssertionError(f"no ratio named {name}")


async def set_up(client, options: Options) -> str:
    for address in [options.api + "/health", options.web + "/api/health"]:
        try:
            response = await client.get(address)
        except httpx2.HTTPError:
            raise AssertionError(f"could not reach {address}") from None
        if response.status_code != 200:
            raise AssertionError(f"{address} answered {response.status_code}")
    case_id = await create_case(client, options)
    upload = await upload_sample(client, options, case_id)
    if upload.status_code != 202:
        raise AssertionError(f"the upload answered {upload.status_code}")
    await wait_for_field(client, options, case_id, "status", "ready", READY_SECONDS)
    started = time.monotonic()
    await wait_for_field(client, options, case_id, "search_status", "indexed", INDEXED_SECONDS)
    print(f"  setup: the sample was indexed {time.monotonic() - started:.1f} s after it was read")
    analysis = (await client.get(f"{options.web}/api/cases/{case_id}/analysis")).json()
    value = find_ratio(analysis, "current_ratio")["value"]
    if value != "1.10":
        raise AssertionError(f"current_ratio is {value}, not 1.10: the sample is not used")
    found = await client.get(
        f"{options.web}/api/cases/{case_id}/search",
        params={"q": "current assets", "mode": "hybrid", "k": 5},
    )
    if len(found.json()["results"]) == 0:
        raise AssertionError("a search for 'current assets' found nothing")
    return case_id


# ---------- The scenarios ----------


def read_addresses(options: Options, case_id: str) -> dict:
    base = f"{options.web}/api/cases"
    return {
        "cases list": f"{base}?limit=20",
        "one case": f"{base}/{case_id}",
        "analysis": f"{base}/{case_id}/analysis",
    }


# Each endpoint alone, one request after another (no load), then all three in turn
# under load. Under load each endpoint keeps its own times, so the slow one is named.
async def read_scenario(client, options: Options, case_id: str) -> ScenarioResult:
    addresses = read_addresses(options, case_id)
    for name, address in addresses.items():
        alone = ScenarioResult(f"  {name} alone")
        await run_with_users(client, alone, [address] * options.sizes.single_user_requests, 1)
        print(report_line(alone))

    per_endpoint = {}
    for name in addresses:
        per_endpoint[name] = ScenarioResult(f"  {name} under load")
    queue = asyncio.Queue()
    for number in range(options.sizes.read_requests // 3):
        for name, address in addresses.items():
            queue.put_nowait((name, address))

    async def one_user():
        while not queue.empty():
            name, address = queue.get_nowait()
            await timed(client, per_endpoint[name], "GET", address)

    started = time.perf_counter()
    users = []
    for number in range(options.sizes.read_users):
        users.append(one_user())
    await asyncio.gather(*users)
    elapsed = time.perf_counter() - started

    result = ScenarioResult("read")
    result.seconds = elapsed
    for name in addresses:
        per_endpoint[name].seconds = elapsed
        result.times_ms = result.times_ms + per_endpoint[name].times_ms
        result.errors = result.errors + per_endpoint[name].errors
    print(report_line(result))
    for name in addresses:
        print(report_line(per_endpoint[name]))
    return result


async def search_scenario(client, options: Options, case_id: str) -> ScenarioResult:
    addresses = []
    for number in range(options.sizes.search_requests):
        question = QUESTIONS[number % len(QUESTIONS)]
        query = httpx2.QueryParams({"q": question, "mode": "hybrid", "k": 5})
        addresses.append(f"{options.web}/api/cases/{case_id}/search?{query}")
    result = ScenarioResult("search")
    await run_with_users(client, result, addresses, options.sizes.search_users)
    print(report_line(result))
    return result


class UploadResult:
    def __init__(self):
        self.answers = ScenarioResult("upload answer")
        self.ready_seconds = None  # None when not every document became ready in time
        self.failed_documents = 0


async def wait_until_all_ready(client, options: Options, case_ids: list[str], started: float):
    while True:
        unfinished = 0
        failed = 0
        for case_id in case_ids:
            documents = (await client.get(f"{options.web}/api/cases/{case_id}/documents")).json()
            # A case whose upload was refused has no document: it can never be ready.
            if len(documents) == 0:
                failed = failed + 1
            for document in documents:
                if document["status"] == "failed":
                    failed = failed + 1
                elif document["status"] != "ready":
                    unfinished = unfinished + 1
        if unfinished == 0:
            return time.perf_counter() - started, failed
        if time.perf_counter() - started > UPLOADS_READY_SECONDS:
            return None, failed
        await asyncio.sleep(0.5)


async def upload_scenario(client, options: Options) -> UploadResult:
    result = UploadResult()
    case_ids = []
    for number in range(options.sizes.uploads):
        case_ids.append(await create_case(client, options))

    files_content = SAMPLE.read_bytes()

    async def one_upload(case_id: str):
        files = {"file": (SAMPLE.name, files_content, "application/pdf")}
        address = f"{options.web}/api/cases/{case_id}/documents"
        response = await timed(client, result.answers, "POST", address, files=files)
        # A 2xx other than 202 is still not the answer the spec asks for.
        if response is not None and response.status_code != 202 and response.status_code < 300:
            result.answers.errors = result.answers.errors + 1
            result.answers.times_ms.pop()

    started = time.perf_counter()
    uploads = []
    for case_id in case_ids:
        uploads.append(one_upload(case_id))
    await asyncio.gather(*uploads)
    result.answers.seconds = time.perf_counter() - started
    print(report_line(result.answers))

    seconds, failed = await wait_until_all_ready(client, options, case_ids, started)
    result.ready_seconds = seconds
    result.failed_documents = failed
    if seconds is None:
        print(f"upload processing: not all {len(case_ids)} documents ready within {UPLOADS_READY_SECONDS} s")
    else:
        ready = len(case_ids) - failed
        per_minute = 0.0
        if seconds > 0:
            per_minute = ready / seconds * 60
        print(
            f"upload processing: {ready} of {len(case_ids)} documents ready in {seconds:.1f} s "
            f"({per_minute:.0f} ready per minute), {failed} failed or missing"
        )
    return result


# ---------- The budgets ----------


def judge_budget(title: str, p95, errors: int, budget_ms: int) -> bool:
    passed = within_budget(p95, errors, budget_ms)
    word = "FAIL"
    if passed:
        word = "pass"
    print(f"  {word}  {title}: p95 {shown(p95)} ms (budget {budget_ms} ms), errors {errors}")
    return passed


def judge_processing(upload: UploadResult) -> bool:
    passed = upload.ready_seconds is not None and upload.failed_documents == 0
    word = "FAIL"
    if passed:
        word = "pass"
    seconds = "-"
    if upload.ready_seconds is not None:
        seconds = f"{upload.ready_seconds:.1f}"
    print(
        f"  {word}  upload processing: all ready in {seconds} s "
        f"(budget {UPLOADS_READY_SECONDS} s), failed {upload.failed_documents}"
    )
    return passed


async def run_all(options: Options) -> int:
    within = 0
    async with httpx2.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
        try:
            case_id = await set_up(client, options)
        except Exception as error:
            print(f"  FAIL  setup: {type(error).__name__}: {error}")
            print("  NOT RUN  read, search, upload answer, upload processing")
            print("perf: 0 of 4 within budget")
            return 1

        print("Results:")
        try:
            read = await read_scenario(client, options, case_id)
            if judge_budget("read", percentile(read.times_ms, 95), read.errors, READ_P95_BUDGET):
                within = within + 1
        except Exception as error:
            print(f"  FAIL  read: {type(error).__name__}: {error}")

        try:
            search = await search_scenario(client, options, case_id)
            if judge_budget("search", percentile(search.times_ms, 95), search.errors, SEARCH_P95_BUDGET):
                within = within + 1
        except Exception as error:
            print(f"  FAIL  search: {type(error).__name__}: {error}")

        try:
            upload = await upload_scenario(client, options)
            answers = upload.answers
            if judge_budget("upload answer", percentile(answers.times_ms, 95), answers.errors, UPLOAD_ANSWER_P95_BUDGET):
                within = within + 1
            if judge_processing(upload):
                within = within + 1
        except Exception as error:
            print(f"  FAIL  upload: {type(error).__name__}: {error}")

    print(f"perf: {within} of 4 within budget")
    if within == 4:
        return 0
    return 1


def main(arguments: list[str]) -> int:
    options = read_options(arguments)
    return asyncio.run(run_all(options))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
