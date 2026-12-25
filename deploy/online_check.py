# Checks of the app as it would run on a server: HTTPS, the shared password, backups and
# restore (spec 15b, O1 to O10). Everything runs on this computer, with a test certificate.
#
# It uses the smoke project, never your own app, and changes its data. Start it like this
# (the first settings are those of deploy/smoke.py):
#   export COMPOSE_PROJECT_NAME=finsight-smoke FINSIGHT_DB_PORT=15433 FINSIGHT_REDIS_PORT=16379
#   export FINSIGHT_WEB_PORT=18080 FINSIGHT_API_PORT=18001 RATE_LIMIT_PER_MINUTE=100000
#   export SITE_ADDRESS=localhost DEMO_PASSWORD='a test $password #1' BACKUP_FOLDER=/tmp/finsight-backups
#   export ONLINE_HTTP_PORT=18081 ONLINE_HTTPS_PORT=18443
#   docker compose --profile app --profile online up -d --build --wait
#   python deploy/online_check.py
#
# It prints "pass" or "FAIL" for each check and "online: N of 10"; it exits 1 on any failure.

import base64
import json
import os
import signal
import subprocess
import sys
import time

import httpx2

import smoke

PROJECT = "finsight-smoke"
WEB = "http://127.0.0.1:18080"
API = "http://127.0.0.1:18001"
HTTPS_CODE = "https://localhost:18443"
PLAIN_HTTP = "http://localhost:18081"
USER = "demo"
RESTORE = str(smoke.REPO / "deploy" / "online" / "restore.sh")

NEEDED_SETTINGS = {
    "COMPOSE_PROJECT_NAME": PROJECT,
    "SITE_ADDRESS": "localhost",
    "ONLINE_HTTP_PORT": "18081",
    "ONLINE_HTTPS_PORT": "18443",
    # Never the folder with your own backups: O9 renames files in it.
    "BACKUP_FOLDER": "/tmp/finsight-backups",
}


# restore.sh works on the project in COMPOSE_PROJECT_NAME. Without these settings it could
# replace the database of your own app, so nothing starts without them.
def stop_unless_smoke_project() -> None:
    for name, value in NEEDED_SETTINGS.items():
        if os.environ.get(name) != value:
            print(f"Refused: set {name}={value} first (see the top of this file).")
            raise SystemExit(2)
    if len(os.environ.get("DEMO_PASSWORD", "")) == 0:
        print("Refused: set DEMO_PASSWORD first (see the top of this file).")
        raise SystemExit(2)


# ---------- Talking to Docker ----------


# Runs one docker compose command and gives the whole result, also of a failure.
def docker_compose(arguments: list[str]) -> subprocess.CompletedProcess:
    command = ["docker", "compose", "--profile", "app", "--profile", "online"] + arguments
    return subprocess.run(
        command, cwd=smoke.REPO, capture_output=True, text=True, timeout=180,
        stdin=subprocess.DEVNULL,
    )


# The same, but a failure is an error.
def compose(arguments: list[str]) -> str:
    result = docker_compose(arguments)
    assert result.returncode == 0, f"{arguments[0]}: {result.stderr[-300:]}"
    return result.stdout


def run_sql(sql: str, database: str = "finsight_app") -> str:
    command = ["exec", "-T", "db", "psql", "-U", "finsight", "-d", database, "-Atc", sql]
    return compose(command).strip()


def backup_files() -> list[str]:
    names = []
    for name in compose(["exec", "-T", "backup", "ls", "/backups"]).split():
        if name.endswith(".dump"):
            names.append(name)
    return sorted(names)


# ---------- The checks ----------


def o1_https_and_redirect(visitor, stranger):
    page = visitor.get(HTTPS_CODE + "/")
    assert page.status_code == 200, page.status_code
    assert "<app-root" in page.text, "not the app's page"
    health = visitor.get(HTTPS_CODE + "/api/health")
    assert health.json()["status"] == "ok", health.text
    plain = stranger.get(PLAIN_HTTP + "/cases/1")
    assert plain.status_code in (301, 308), plain.status_code
    assert plain.headers["location"].startswith("https://localhost"), plain.headers


# Only the https service may be reached from other computers.
def o2_only_https_is_public(visitor, stranger):
    public = []
    for line in compose(["ps", "--format", "json"]).splitlines():
        container = json.loads(line)
        for port in container["Publishers"] or []:
            if port["PublishedPort"] != 0 and port["URL"] != "127.0.0.1":
                public.append((container["Service"], port["TargetPort"]))
    assert set(public) == {("https", 80), ("https", 443)}, public


def o3_password(visitor, stranger):
    password = os.environ["DEMO_PASSWORD"]
    wrong_logins = [None, (USER, "wrong password"), ("admin", password), (USER, "")]
    for path in ["/", "/api/health", "/api/cases", "/api/docs"]:
        for login in wrong_logins:
            answer = stranger.get(HTTPS_CODE + path, auth=login)
            assert answer.status_code == 401, f"{path} answered {answer.status_code}"
            assert "app-root" not in answer.text and "status" not in answer.text, "it shows content"
        assert visitor.get(HTTPS_CODE + path).status_code == 200, path
    logs = compose(["logs", "--no-color", "https"])
    assert password not in logs, "the password is in the log"


GOOD_SETTINGS = {"SITE_ADDRESS": "localhost", "DEMO_USER": USER, "DEMO_PASSWORD": "long enough 123"}
BAD_SETTINGS = [
    ("SITE_ADDRESS", "", "Set SITE_ADDRESS in .env"),
    ("SITE_ADDRESS", "https://demo.example.com", "only a host name"),
    ("SITE_ADDRESS", "demo.example.com:8443", "only a host name"),
    ("SITE_ADDRESS", "demo.example.com/x", "only a host name"),
    ("SITE_ADDRESS", "a.com b.com", "only a host name"),
    ("SITE_ADDRESS", "localhost.", "only a host name"),
    ("SITE_ADDRESS", "demo..com", "only a host name"),
    ("SITE_ADDRESS", "203.0.113.5", "only a host name"),
    ("DEMO_PASSWORD", "", "Set DEMO_PASSWORD in .env"),
    ("DEMO_PASSWORD", "eleven char", "at least 12 characters"),
    ("DEMO_PASSWORD", "x" * 73, "at most 72 characters"),
    ("DEMO_USER", "two words", "DEMO_USER may have only"),
]


def o4_refuses_to_start_unsafely(visitor, stranger):
    for name, value, message in BAD_SETTINGS:
        settings = dict(GOOD_SETTINGS)
        settings[name] = value
        command = ["run", "--rm", "--no-deps", "-T"]
        for key, text in settings.items():
            command = command + ["-e", f"{key}={text}"]
        result = docker_compose(command + ["https"])
        assert result.returncode == 1, f"{name}={value!r} ended with {result.returncode}"
        assert message in result.stderr, f"{name}={value!r}: {result.stderr[-200:]}"


# Runs inside the worker container: one AI request through Caddy, from another address
# than this script's. The certificate is for "localhost", so the connection names that.
THROUGH_CADDY = """
import socket, ssl, sys
context = ssl.create_default_context()
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE
plain = socket.create_connection(('https', 443), timeout=10)
secure = context.wrap_socket(plain, server_hostname='localhost')
lines = ['POST {path} HTTP/1.1', 'Host: localhost', 'Authorization: Basic {login}',
         'Content-Length: 0', 'Connection: close', '', '']
secure.sendall('\\r\\n'.join(lines).encode())
print(secure.recv(100).decode().split(' ')[1])
"""


# Behind Caddy each visitor still has their own limit, and a made-up address does not help.
def o5_rate_limit_counts_visitors(visitor, stranger):
    limit = int(smoke.container_environment(smoke_options(), "api")["RATE_LIMIT_AI_PER_MINUTE"])
    path = f"/api/cases/{smoke.NO_SUCH_CASE}/agent-runs"
    codes = []
    # The minute can change once on the way, and the count then starts again.
    for number in range(2 * limit + 1):
        made_up = {"X-Forwarded-For": f"203.0.113.{number + 1}"}
        codes.append(visitor.post(HTTPS_CODE + path, headers=made_up).status_code)
        if codes[-1] == 429:
            break
    assert codes[-1] == 429, f"all accepted: {set(codes)}"
    login = base64.b64encode(f"{USER}:{os.environ['DEMO_PASSWORD']}".encode()).decode()
    script = THROUGH_CADDY.format(path=path, login=login)
    other_visitor = compose(["exec", "-T", "worker", "python", "-c", script]).strip()
    assert other_visitor == "404", f"another visitor got {other_visitor}"


def o6_safety_headers(visitor, stranger):
    # Also on the answer that asks for the password.
    for person, code in [(visitor, 200), (stranger, 401)]:
        answer = person.get(HTTPS_CODE + "/")
        headers = answer.headers
        assert answer.status_code == code, answer.status_code
        assert headers["strict-transport-security"] == "max-age=2592000", headers
        assert headers["x-content-type-options"] == "nosniff", headers
        assert headers["x-frame-options"] == "DENY", headers
        assert headers["referrer-policy"] == "same-origin", headers
        assert "server" not in headers, headers

    for site, expected in [("cross-site", 403), ("same-site", 403), ("same-origin", 201), ("none", 201)]:
        answer = visitor.post(
            HTTPS_CODE + "/api/cases", json=smoke.NEW_CASE, headers={"Sec-Fetch-Site": site}
        )
        assert answer.status_code == expected, f"{site}: {answer.status_code}"
    # Following a link from another website still works.
    link = visitor.get(HTTPS_CODE + "/", headers={"Sec-Fetch-Site": "cross-site"})
    assert link.status_code == 200, link.status_code

    assert visitor.get(HTTPS_CODE + "/api/metrics").status_code == 404
    assert stranger.get(WEB + "/api/metrics").status_code == 404
    assert stranger.get(API + "/metrics").status_code == 200


def new_case(visitor, name: str) -> str:
    case = {**smoke.NEW_CASE, "company_name": name}
    response = visitor.post(HTTPS_CODE + "/api/cases", json=case)
    assert response.status_code == 201, response.text
    return response.json()["id"]


# A case with the sample statement, read by the worker.
def case_with_document(visitor, name: str) -> str:
    case_id = new_case(visitor, name)
    address = f"{HTTPS_CODE}/api/cases/{case_id}/documents"
    files = {"file": (smoke.SAMPLE.name, smoke.SAMPLE.read_bytes(), "application/pdf")}
    assert visitor.post(address, files=files).status_code == 202
    deadline = time.monotonic() + smoke.WAIT_SECONDS
    while visitor.get(address).json()[0]["status"] != "ready":
        assert time.monotonic() < deadline, "the sample was not read in time"
        time.sleep(0.5)
    return case_id


def current_ratio(visitor, case_id: str) -> str:
    analysis = visitor.get(f"{HTTPS_CODE}/api/cases/{case_id}/analysis").json()
    return smoke.find_ratio(analysis, "current_ratio")["value"]


def o7_streaming_and_uploads(visitor, stranger):
    case_id = case_with_document(visitor, "Al Noor Foods LLC")
    assert current_ratio(visitor, case_id) == "1.10"
    address = f"{HTTPS_CODE}/api/cases/{case_id}"

    # The AI limit of this minute was used up by O5: wait for the next one.
    question = {"question": "What is the current ratio?"}
    for number in range(65):
        with visitor.stream("POST", address + "/ask", json=question) as answer:
            if answer.status_code == 200:
                assert answer.headers["content-type"].startswith("text/event-stream"), answer.headers
                text = "".join(answer.iter_text())
                break
        time.sleep(1)
    else:
        raise AssertionError(f"the question got {answer.status_code}")
    assert text.count("event:") >= 2, text[:300]

    too_big = {"file": ("big.pdf", bytes(smoke.TEN_MIB + 1), "application/pdf")}
    refused = visitor.post(address + "/documents", files=too_big)
    assert refused.status_code == 413, refused.status_code
    assert refused.json()["detail"] == smoke.TOO_BIG, refused.text


def o8_backup(visitor, stranger):
    names = backup_files()
    assert len(names) >= 1, "there is no backup"
    listing = compose(["exec", "-T", "backup", "ls", "-l", f"/backups/{names[-1]}"])
    assert listing.startswith("-rw-------"), listing
    # A restart does not add one while the newest is new enough.
    compose(["restart", "backup"])
    compose(["up", "-d", "--no-build", "--wait", "backup"])
    assert backup_files() == names, backup_files()


# Makes a backup now, by moving the older ones out of sight for the backup program.
def fresh_backup() -> str:
    before = backup_files()
    script = "cd /backups && for f in finsight_app-*.dump; do mv $f older-$f; done"
    compose(["exec", "-T", "backup", "sh", "-c", script])
    compose(["restart", "backup"])
    deadline = time.monotonic() + 60
    while True:
        new = []
        for name in backup_files():
            if name.startswith("finsight_app-"):
                new.append(name)
        if len(new) == 1:
            return new[0]
        assert time.monotonic() < deadline, f"no new backup: {before}"
        time.sleep(1)


def restore(name: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", RESTORE, f"backups/{name}"], capture_output=True, text=True, timeout=180,
        stdin=subprocess.DEVNULL,
    )


# Starts a restore and breaks the connection to it, as when an SSH session is lost.
def restore_with_a_lost_connection(name: str) -> None:
    process = subprocess.Popen(
        ["sh", RESTORE, name], text=True, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    for line in process.stdout:
        if "loading it into a new database" in line:
            break
    process.stdout.close()
    os.killpg(process.pid, signal.SIGHUP)
    process.wait(timeout=120)
    assert process.returncode == 1, process.returncode


# Waits until the app answers again, and gives the names of all companies.
def companies_after_restart(visitor) -> list[str]:
    deadline = time.monotonic() + 60
    while True:
        answer = visitor.get(HTTPS_CODE + "/api/cases?limit=100")
        if answer.status_code == 200:
            names = []
            for case in answer.json():
                names.append(case["company_name"])
            return names
        assert time.monotonic() < deadline, f"still {answer.status_code}"
        time.sleep(1)


def databases() -> list[str]:
    return run_sql("SELECT datname FROM pg_database ORDER BY datname").split()


def o9_restore(visitor, stranger):
    # The sample names "Al Noor Foods LLC", so its ratios need that company name.
    kept = case_with_document(visitor, "Al Noor Foods LLC")
    name = fresh_backup()
    # Its own name in every run, so a case of an earlier run cannot be taken for it.
    lost_name = f"Made After {name}"
    lost = new_case(visitor, lost_name)

    # A cut-off file changes nothing.
    cut = "cd /backups && head -c 20000 " + name + " > finsight_app-20200101-000000.dump"
    compose(["exec", "-T", "backup", "sh", "-c", cut])
    damaged = restore("finsight_app-20200101-000000.dump")
    assert damaged.returncode != 0, "a cut-off file was accepted"
    assert lost_name in companies_after_restart(visitor), "a case is gone"

    restore_with_a_lost_connection(name)
    assert lost_name in companies_after_restart(visitor), "a case is gone"

    # An update of the tables that fails changes nothing either, and the app runs again.
    # (An unknown version in the backup's own alembic_version table makes it fail.)
    good_version = run_sql("SELECT version_num FROM alembic_version")
    run_sql("UPDATE alembic_version SET version_num = 'unknown'")
    bad_backup = fresh_backup()
    run_sql(f"UPDATE alembic_version SET version_num = '{good_version}'")
    failed = restore(bad_backup)
    assert failed.returncode != 0, "a failed update was accepted"
    assert lost_name in companies_after_restart(visitor), "a case is gone"
    assert "finsight_restore" in databases(), "the leftover this check needs is missing"

    # The real one. The leftover of the failed restore is in the way, and must not matter.
    compose(["exec", "-T", "backup", "mv", f"/backups/older-{name}", f"/backups/{name}"])
    # "docker system prune" removes this finished container; the app must start without it.
    compose(["rm", "-f", "migrate"])
    done = restore(name)
    assert done.returncode == 0, done.stderr[-500:]
    assert f"project {PROJECT}" in done.stdout, done.stdout
    assert lost_name not in companies_after_restart(visitor), "the restore changed nothing"
    assert visitor.get(f"{HTTPS_CODE}/api/cases/{lost}").status_code == 404
    assert current_ratio(visitor, kept) == "1.10"
    pages = visitor.get(f"{HTTPS_CODE}/api/cases/{kept}/documents").json()
    assert pages[0]["status"] == "ready", pages

    # The database from before the restore is still there, with everything in it.
    old = []
    for database in databases():
        if database.startswith("finsight_before_"):
            old.append(database)
    assert len(old) >= 1, "the old database is gone"
    sql = f"SELECT count(*) FROM credit_cases WHERE company_name = '{lost_name}'"
    count = run_sql(sql, old[-1])
    assert count == "1", count
    running = compose(["ps", "--services", "--status", "running"]).split()
    assert {"api", "worker", "backup", "https"} <= set(running), running


# A new api container has another address. nginx finds it without a restart.
def o10_a_new_api_container_is_found(visitor, stranger):
    started = compose(["ps", "-q", "web"])
    # Taking the old address first makes sure that the new container gets another one.
    compose(["rm", "-s", "-f", "api"])
    compose(["run", "-d", "--name", "finsight-smoke-placeholder", "--no-deps", "--entrypoint", "sleep", "worker", "120"])
    try:
        compose(["up", "-d", "--no-build", "--no-deps", "--wait", "api"])
        deadline = time.monotonic() + 30
        while visitor.get(HTTPS_CODE + "/api/health").status_code != 200:
            assert time.monotonic() < deadline, "the new api was not found within 30 s"
            time.sleep(1)
        assert compose(["ps", "-q", "web"]) == started, "web was replaced"
    finally:
        subprocess.run(["docker", "rm", "-f", "finsight-smoke-placeholder"], capture_output=True)


CHECKS = [
    ("O1 the app over HTTPS, plain HTTP is sent there", o1_https_and_redirect),
    ("O2 only the HTTPS service is public", o2_only_https_is_public),
    ("O3 nothing without the right password", o3_password),
    ("O4 refuses to start with unsafe settings", o4_refuses_to_start_unsafely),
    ("O5 the rate limit still counts each visitor", o5_rate_limit_counts_visitors),
    ("O6 safety headers and blocked requests", o6_safety_headers),
    ("O7 streamed answers and uploads", o7_streaming_and_uploads),
    ("O8 a backup, for its owner only", o8_backup),
    ("O9 restore, and restores that fail", o9_restore),
    ("O10 a new api container is found", o10_a_new_api_container_is_found),
]


def smoke_options() -> smoke.Options:
    return smoke.Options(PROJECT, WEB, API)


def main() -> int:
    stop_unless_smoke_project()
    login = (USER, os.environ["DEMO_PASSWORD"])
    passed = 0
    # verify=False: the certificate for "localhost" is a test certificate.
    options = {"timeout": 30, "trust_env": False, "verify": False}
    with httpx2.Client(auth=login, **options) as visitor, httpx2.Client(**options) as stranger:
        for title, check in CHECKS:
            try:
                check(visitor, stranger)
                print(f"  pass  {title}", flush=True)
                passed = passed + 1
            except Exception as error:
                print(f"  FAIL  {title}: {type(error).__name__}: {error}", flush=True)
    print(f"online: {passed} of {len(CHECKS)}")
    if passed == len(CHECKS):
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
