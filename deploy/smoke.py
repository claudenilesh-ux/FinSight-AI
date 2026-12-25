# Smoke checks for the whole app running in Docker (spec 12b, S1 to S7; spec 03a, S8;
# spec 14a, S9; spec 15a, S10 and S11).
#
# Start the app in its own project first (never the "finsight" one), for example:
#   FINSIGHT_DB_PORT=15433 FINSIGHT_REDIS_PORT=16379 FINSIGHT_WEB_PORT=18080 \
#   FINSIGHT_API_PORT=18001 RATE_LIMIT_PER_MINUTE=100000 docker compose -p finsight-smoke --profile app up -d --build --wait
# then:
#   python deploy/smoke.py
# A person checking their own setup on the default ports:
#   python deploy/smoke.py --mine --project finsight --web http://127.0.0.1:8080 --api http://127.0.0.1:8001
#
# It prints "pass" or "FAIL" for each check and "smoke: N of 11"; it exits 1 on any failure.

import argparse
import subprocess
import sys
import time
from pathlib import Path

import httpx2

REPO = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO / "compose.yaml"
SAMPLE = REPO / "samples" / "1-balance-sheet.pdf"
NEW_CASE = {
    "company_name": "Al Noor Foods LLC",
    "requested_amount": "250000",
    "currency": "AED",
    "loan_months": 36,
    "interest_rate": "8",
}
NOT_A_PDF = "The file is not a PDF."
TOO_BIG = "The file is larger than 10 MB."
TEN_MIB = 10 * 1024 * 1024
WAIT_SECONDS = 60
# Where the containers keep the search sorting model (spec 15c).
MODEL_FOLDER = "/models/reranker"
NO_SUCH_CASE = "00000000-0000-4000-8000-000000000000"


class Options:
    def __init__(self, project: str, web: str, api: str):
        self.project = project
        self.web = web.rstrip("/")
        self.api = api.rstrip("/")


def read_options(arguments: list[str]) -> Options:
    parser = argparse.ArgumentParser(description="Smoke checks for FinSight in Docker.")
    parser.add_argument("--project", default="finsight-smoke")
    parser.add_argument("--web", default="http://127.0.0.1:18080")
    parser.add_argument("--api", default="http://127.0.0.1:18001")
    parser.add_argument("--mine", action="store_true", help="allow the project 'finsight'")
    parsed = parser.parse_args(arguments)
    if parsed.project == "finsight" and not parsed.mine:
        print("Refused: the project 'finsight' is the developer's own. Use --mine to allow it.")
        raise SystemExit(2)
    return Options(parsed.project, parsed.web, parsed.api)


# ---------- Talking to Docker ----------


# Runs one docker compose command. A command that fails is an error, so a check can never
# read "no output" as "nothing found" (mistakes.md: never checked is not nothing found).
#   allowed_codes  exit codes that still mean the command ran (find gives 1 for folders
#                  it may not read)
def compose(options: Options, arguments: list[str], allowed_codes: tuple = (0,)) -> str:
    command = ["docker", "compose", "-f", str(COMPOSE_FILE), "-p", options.project]
    result = subprocess.run(command + arguments, capture_output=True, text=True, timeout=60)
    if result.returncode not in allowed_codes:
        raise AssertionError(f"docker compose {arguments[0]} failed with exit code {result.returncode}")
    return result.stdout


def exec_in(options: Options, service: str, arguments: list[str], as_root: bool = False,
            allowed_codes: tuple = (0,)) -> str:
    command = ["exec", "-T"]
    if as_root:
        command = command + ["-u", "0"]
    return compose(options, command + [service] + arguments, allowed_codes).strip()


def container_user(options: Options, service: str) -> str:
    container_id = compose(options, ["ps", "-q", service]).strip()
    command = ["docker", "inspect", "-f", "{{.Config.User}}", container_id]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    return result.stdout.strip()


# ---------- The checks ----------


def s1_health(client, options: Options):
    for address in [options.api + "/health", options.web + "/api/health"]:
        response = client.get(address)
        assert response.status_code == 200, f"{address}: {response.status_code}"
        body = response.json()
        assert body["status"] == "ok", body
        assert body["database"] == "ok", body
        assert body["queue"] == "ok", body


def wait_for_document(client, options: Options, case_id: str) -> dict:
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        documents = client.get(f"{options.web}/api/cases/{case_id}/documents").json()
        assert len(documents) == 1, documents
        if documents[0]["status"] not in ("queued", "processing"):
            return documents[0]
        assert time.monotonic() < deadline, f"still {documents[0]['status']} after {WAIT_SECONDS} s"
        time.sleep(0.5)


def find_ratio(analysis: dict, name: str) -> dict:
    for ratio in analysis["ratios"]:
        if ratio["name"] == name:
            return ratio
    raise AssertionError(f"no ratio named {name}")


def s2_upload_and_ratios(client, options: Options):
    response = client.post(f"{options.web}/api/cases", json=NEW_CASE)
    assert response.status_code == 201, response.text
    case_id = response.json()["id"]
    files = {"file": (SAMPLE.name, SAMPLE.read_bytes(), "application/pdf")}
    upload = client.post(f"{options.web}/api/cases/{case_id}/documents", files=files)
    assert upload.status_code == 202, upload.text
    document = wait_for_document(client, options, case_id)
    assert document["status"] == "ready", document["status"]
    analysis = client.get(f"{options.web}/api/cases/{case_id}/analysis").json()
    value = find_ratio(analysis, "current_ratio")["value"]
    assert value == "1.10", value


def s3_page(client, options: Options):
    home = client.get(options.web + "/")
    other = client.get(options.web + "/cases/anything")
    for response in [home, other]:
        assert response.status_code == 200, response.status_code
        assert response.headers["content-type"].startswith("text/html"), response.headers
    assert home.text == other.text, "the two pages differ"
    assert "<app-root" in home.text, "no <app-root in the page"
    assert home.headers.get("cache-control") == "no-cache", home.headers.get("cache-control")


def upload_zeros(client, options: Options, case_id: str, name: str, size: int):
    files = {"file": (name, bytes(size), "application/pdf")}
    return client.post(f"{options.web}/api/cases/{case_id}/documents", files=files)


def s4_upload_limits(client, options: Options):
    response = client.post(f"{options.web}/api/cases", json=NEW_CASE)
    case_id = response.json()["id"]

    small = upload_zeros(client, options, case_id, "big.pdf", 2 * 1000 * 1000)
    assert small.status_code == 422, small.status_code
    assert small.json()["detail"] == NOT_A_PDF, small.text

    just_over = upload_zeros(client, options, case_id, "huge.pdf", TEN_MIB + 1)
    assert just_over.status_code == 413, just_over.status_code
    assert just_over.json()["detail"] == TOO_BIG, just_over.text

    # Past the API's own request limit: its plain answer, not nginx's HTML page.
    larger = upload_zeros(client, options, case_id, "huger.pdf", TEN_MIB + TEN_MIB // 20)
    assert larger.status_code == 413, larger.status_code
    assert larger.headers["content-type"].startswith("text/plain"), larger.headers
    assert larger.text == "Content Too Large", larger.text


def s5_same_answer(client, options: Options):
    through_web = client.get(options.web + "/api/cases?limit=1")
    direct = client.get(options.api + "/cases?limit=1")
    assert through_web.status_code == 200
    assert through_web.json() == direct.json(), "the web and the API gave different lists"


def s6_users_and_no_env_files(client, options: Options):
    expected = {"api": "10001", "worker": "10001", "web": "101"}
    for service, uid in expected.items():
        found = exec_in(options, service, ["id", "-u"])
        assert found == uid, f"{service} runs as {found!r}, not {uid}"
    for service in ["api", "web"]:
        command = ["find", "/", "-xdev", "-name", ".env*", "-not", "-name", ".env.example"]
        # Judged by the output only: find also reports folders it may not read.
        found = exec_in(options, service, command, as_root=True, allowed_codes=(0, 1))
        assert found == "", f"{service} holds: {found}"
    assert container_user(options, "api") == "finsight", container_user(options, "api")
    assert container_user(options, "web") == "101", container_user(options, "web")


# The container's environment as a dictionary (values are compared, never printed).
def container_environment(options: Options, service: str) -> dict:
    found = {}
    for line in exec_in(options, service, ["env"]).split("\n"):
        if "=" in line:
            name, value = line.split("=", 1)
            found[name] = value
    return found


def s7_settings(client, options: Options):
    settings = container_environment(options, "api")
    for name in ["DATABASE_URL", "REDIS_URL", "LLM_PROMPTS_FOLDER"]:
        assert name in settings, f"{name} is missing"
    # Compared only, never printed: the address holds the password.
    assert settings["DATABASE_URL"].endswith("@db:5432/finsight_app"), "DATABASE_URL is not db:5432/finsight_app"
    assert settings["REDIS_URL"] == "redis://redis:6379/4", "REDIS_URL is not redis://redis:6379/4"
    assert settings["LLM_PROMPTS_FOLDER"] == "", "LLM_PROMPTS_FOLDER is not empty"
    # A person checking their own setup (--mine) may have chosen another value for these two.
    assert settings.get("ANALYSIS_CACHE") in ["on", "off"], "ANALYSIS_CACHE is not on or off"
    rerankers = ["none", "lexical", "cross_encoder"]
    assert settings.get("RERANKER") in rerankers, f"RERANKER is not one of {rerankers}"
    assert settings.get("RERANKER_CACHE_FOLDER") == MODEL_FOLDER, f"RERANKER_CACHE_FOLDER is not {MODEL_FOLDER}"


# Spec 03a: the worker image can read scanned pages (Tesseract's English data is found).
def s8_ocr_available(client, options: Options):
    command = ["python", "-c", "from pdf.ocr import ocr_available; assert ocr_available()"]
    exec_in(options, "worker", command)


# Runs inside the worker container: the same AI request from another address.
ASK_FROM_WORKER = """
import urllib.error, urllib.request
request = urllib.request.Request('http://web:8080{path}', data=b'{{}}', method='POST')
try:
    print(urllib.request.urlopen(request, timeout=10).status)
except urllib.error.HTTPError as error:
    print(error.code)
"""


# Spec 14a: one visitor's AI requests are limited, a made-up address does not help, and
# another visitor is not affected (so nginx passes on each visitor's real address).
# The case does not exist, so an accepted request gets 404 and no model is called.
def s9_rate_limit(client, options: Options):
    text = container_environment(options, "api").get("RATE_LIMIT_AI_PER_MINUTE", "")
    assert text != "", "the AI rate limit is switched off"
    limit = int(text)
    path = f"/api/cases/{NO_SUCH_CASE}/agent-runs"
    refused = None
    # The minute can change once on the way, and the count then starts again.
    for number in range(2 * limit + 1):
        made_up = {"X-Forwarded-For": f"203.0.113.{number % 250 + 1}"}
        response = client.post(options.web + path, headers=made_up)
        if response.status_code == 429:
            refused = response
            break
        assert response.status_code == 404, response.status_code
    assert refused is not None, f"{2 * limit + 1} AI requests were all accepted"
    assert 1 <= int(refused.headers["retry-after"]) <= 60, refused.headers
    other_visitor = exec_in(options, "worker", ["python", "-c", ASK_FROM_WORKER.format(path=path)])
    assert other_visitor != "429", "another visitor was refused too"
    general = client.get(options.web + "/api/cases?limit=1")
    assert general.status_code == 200, f"a normal request got {general.status_code}"


# The number of GET /version requests the API has counted, over all its processes.
def counted_version_requests(client, options: Options) -> float:
    page = client.get(options.api + "/metrics")
    assert page.status_code == 200, page.status_code
    start = 'finsight_http_requests_total{method="GET",route="/version",status="2xx"} '
    for line in page.text.splitlines():
        if line.startswith(start):
            return float(line[len(start):])
    return 0.0


# Spec 15a: each API process counts for itself, and /metrics adds them up. A new
# connection for each request, so more than one process gets some of them.
def s10_metrics_of_all_processes(client, options: Options):
    before = counted_version_requests(client, options)
    for number in range(20):
        response = client.get(options.api + "/version", headers={"Connection": "close"})
        assert response.status_code == 200, response.status_code
    after = counted_version_requests(client, options)
    assert after - before == 20, f"20 requests were counted as {after - before}"


# Runs inside the api container: counts the processes that uvicorn started for requests.
# The name is in two halves, so this script does not find itself.
COUNT_PROCESSES = """
from pathlib import Path
found = 0
for file in Path('/proc').glob('[0-9]*/cmdline'):
    if b'spawn' + b'_main' in file.read_bytes():
        found = found + 1
print(found)
"""


# Spec 15a: the API runs with as many processes as API_PROCESSES says.
def s11_api_processes(client, options: Options):
    wanted = container_environment(options, "api")["API_PROCESSES"]
    found = exec_in(options, "api", ["python", "-c", COUNT_PROCESSES])
    assert found == wanted, f"{found} processes, not {wanted}"


# Spec 15c: the search sorting model can be downloaded by the normal user, and what one
# container saves in the volume is there for the other.
def s12_model_folder(client, options: Options):
    test_file = f"{MODEL_FOLDER}/smoke-test"
    exec_in(options, "api", ["touch", test_file])
    try:
        exec_in(options, "worker", ["ls", test_file])
    finally:
        exec_in(options, "worker", ["rm", test_file])
    folder = container_environment(options, "api").get("HF_HOME", "")
    assert folder.startswith(MODEL_FOLDER + "/"), f"HF_HOME is {folder!r}"


CHECKS = [
    ("S1 health through the API and the web", s1_health),
    ("S2 upload a statement and read current_ratio 1.10", s2_upload_and_ratios),
    ("S3 the page, its fallback and no-cache", s3_page),
    ("S4 upload limits answer with the API's messages", s4_upload_limits),
    ("S5 the web and the API give the same case list", s5_same_answer),
    ("S6 normal users and no .env file in the images", s6_users_and_no_env_files),
    ("S7 the app's own database, queue and settings", s7_settings),
    ("S8 the worker can read scanned pages (OCR)", s8_ocr_available),
    ("S9 the AI rate limit counts each visitor", s9_rate_limit),
    ("S10 /metrics adds up all API processes", s10_metrics_of_all_processes),
    ("S11 the API runs as API_PROCESSES processes", s11_api_processes),
    ("S12 the folder of the search sorting model", s12_model_folder),
]


def main(arguments: list[str]) -> int:
    options = read_options(arguments)
    passed = 0
    with httpx2.Client(timeout=30, trust_env=False) as client:
        for title, check in CHECKS:
            try:
                check(client, options)
                print(f"  pass  {title}")
                passed = passed + 1
            except Exception as error:
                print(f"  FAIL  {title}: {type(error).__name__}: {error}")
    print(f"smoke: {passed} of {len(CHECKS)}")
    if passed == len(CHECKS):
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
