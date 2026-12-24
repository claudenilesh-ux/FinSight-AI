# 12b: Run the whole app with Docker

- **Status:** Approved (2026-12-24, after two spec checks; the second one's serious finding B1 and its small findings are applied below)
- **Roadmap item:** Phase 12, "Dockerfiles for API, worker and web; one compose file for all; deployment notes"
- **Branch:** `feat/12b-docker-app`

## Goal

Someone with only Docker can run all of FinSight (database, Redis, API, worker and web app) from a clean clone with one command, and open it in a browser. The images hold no secret and run as a normal user, not root. The Docker app never touches the data of the everyday local setup.

## User steps

1. `cp .env.example .env` and set `POSTGRES_PASSWORD` (as today).
2. `docker compose --profile app up -d --build --wait`.
3. Open http://localhost:8080. Create a case, upload `samples/1-balance-sheet.pdf`, and see its ratios, as in the local setup.
4. `docker compose --profile app down` stops it; the data stays in the volumes.

## Decisions

- **A profile, not the default.** The app services are in the `app` profile. A plain `docker compose up -d --wait` still starts only the database and Redis, so the everyday local setup (API and worker run from the venv on port 8000) does not change. The roadmap's "done when" is reworded to `docker compose --profile app up`.
- **Its own database and queue.** The Docker app uses the database `finsight_app` (on the same PostgreSQL server) and Redis database 4. The venv setup keeps `finsight` and Redis database 0. So the two never share rows or jobs, and the Docker app's mock embeddings never mix with a local Ollama index.
- **Agents and CI use their own Compose project.** Every automated run (workers, verifier, judge, CI) uses `docker compose -p finsight-smoke` with the host ports moved (R9), so it has its own volumes and never runs `down -v` on Nilesh's `finsight` project. `deploy/smoke.py` refuses the project `finsight` unless `--mine` is given (a person checking their own setup).
- **No `env_file`.** The containers get only the keys listed in R6, filled from `.env` by Compose's own `${...}` interpolation. Every other setting takes its code default, so a local value that makes sense outside Docker (a 127.0.0.1 address, a host folder, a test mode, a backup model) never reaches a container.
- **One backend image** for the API, the worker and the migration, with a different command each.
- **Migrations run once, before the API and the worker**, in a one-shot `migrate` service: it creates the database `finsight_app` if it is missing, then runs `alembic upgrade head`.
- **The web image serves the built Angular app with nginx** and passes `/api/` to the API with the `/api` prefix removed, exactly as `frontend/proxy.conf.json` does in development. The browser never calls the API directly, so no CORS change is needed.
- **Free by default.** Inside Docker the model and embedding providers default to `mock`.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `backend/Dockerfile`, build context `backend/`: `FROM python:3.13.18-slim`; `pip install --no-cache-dir -r requirements.txt`; copies the context into `/app`; creates user `finsight` (uid 10001, gid 10001) and ends with `USER finsight` (the name, so `Config.User` reads `finsight`). Default command `uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log` (no access log, so search questions in URLs are not printed; spec 12a). | smoke S6 |
| R2 | `frontend/Dockerfile`, build context `frontend/`: stage `build` is `node:22.24.0-slim` with `npm ci` and `npm run build`; stage two is `nginx:1.30.9-alpine` with `COPY --from=build /app/dist/finsight-web/browser /usr/share/nginx/html`, `COPY nginx.conf /etc/nginx/nginx.conf`, and `USER 101` (the image's `nginx` user). | smoke S6 |
| R3 | `frontend/nginx.conf` is a whole `nginx.conf` with no `user` line: `pid /tmp/nginx.pid;`; `client_body_temp_path`, `proxy_temp_path`, `fastcgi_temp_path`, `uwsgi_temp_path` and `scgi_temp_path` under `/tmp`; listens on 8080; `client_max_body_size 11m` (the API refuses files over 10 MiB itself, with its own JSON message); `location /api/` proxies to `http://api:8000/` (prefix removed) with `proxy_buffering off` and `proxy_read_timeout 120s` (answers are streamed, spec 06); `index.html` is sent with `Cache-Control: no-cache`; any other path that is not a file serves `index.html` (the app has no routes today; this keeps a reload working once it does). | smoke S3, S4 |
| R4 | `backend/.dockerignore` and `frontend/.dockerignore` each hold `**/.env*`, `!**/.env.example`, `**/__pycache__`, `**/.pytest_cache`, `**/.ruff_cache`, `**/*.log`; the frontend one also `node_modules`, `dist`, `.angular`. No image holds a file whose name starts with `.env`. | smoke S6 |
| R5 | `compose.yaml` adds `migrate`, `api`, `worker` and `web`, all with `profiles: ["app"]`. `db` and `redis` keep no profile. | `docker compose config` |
| R6 | `api`, `worker` and `migrate` get exactly these environment keys (no `env_file`): `DATABASE_URL=postgresql+psycopg://finsight:${POSTGRES_PASSWORD}@db:5432/finsight_app`; `REDIS_URL=redis://redis:6379/4`; `LLM_PROVIDER=${DOCKER_LLM_PROVIDER:-mock}`; `EMBEDDING_PROVIDER=${DOCKER_EMBEDDING_PROVIDER:-mock}`; `OLLAMA_URL=${DOCKER_OLLAMA_URL:-http://host.docker.internal:11434}`; `OLLAMA_MODEL=${OLLAMA_MODEL:-llama3.2:3b}`; `OLLAMA_EMBED_MODEL=${OLLAMA_EMBED_MODEL:-nomic-embed-text}` (the code defaults); `GEMINI_API_KEY=${GEMINI_API_KEY:-}`; `GEMINI_MODEL=${GEMINI_MODEL:-}`; `LLM_PROMPTS_FOLDER=` (empty, not missing). `extra_hosts: host.docker.internal:host-gateway`. The `DOCKER_*` keys are documented in `.env.example`. | smoke S7 |
| R7 | Start order: `migrate` waits for `db` healthy; `api` and `worker` wait for `migrate` `service_completed_successfully` and `redis` healthy; `web` waits for `api` healthy. `migrate` has `restart: "no"`; the others `restart: unless-stopped`. | smoke S1 |
| R8 | Health checks: `api` runs `python -c` with `urllib.request` against `http://127.0.0.1:8000/health` (port 8000 inside its own container) and needs 200; `web` runs `wget -q -O /dev/null http://127.0.0.1:8080/`; `worker` runs `python -c` that reads `http://127.0.0.1:9101/metrics` (the worker's metrics port, bound to 127.0.0.1 inside its container) and needs 200, so a worker in a restart loop fails `up --wait`. | smoke S1 |
| R9 | Host ports, all on 127.0.0.1 and overridable: `db` `${FINSIGHT_DB_PORT:-5433}`, `redis` `${FINSIGHT_REDIS_PORT:-6379}`, `web` `${FINSIGHT_WEB_PORT:-8080}`, `api` `${FINSIGHT_API_PORT:-8001}`. The worker's metrics port is not published. Automated runs use 15433, 16379, 18080 and 18001. | config |
| R10 | `backend/database/create_app_database.py`: connects to the database `postgres` with the user and password of `DATABASE_URL`, creates the database named in `DATABASE_URL` if it is missing (name checked against `[a-z_]{1,40}`, quoted as an identifier), and prints one line without the password. `migrate`'s command is `sh -c "python -m database.create_app_database && alembic upgrade head"`. It turns the `postgresql+psycopg://` address into a plain one with SQLAlchemy `make_url` and runs `CREATE DATABASE` in autocommit. Unit tests (through the test lock) use the scratch name `finsight_createtest`, drop it after each test and never touch `finsight`: missing → created, present → nothing, a bad name → refused. The worker's command is `arq worker.WorkerSettings`. | backend tests |
| R11 | `deploy/smoke.py` (standard library plus `httpx2`) takes `--project NAME --web URL --api URL` (defaults `finsight-smoke`, `http://127.0.0.1:18080`, `http://127.0.0.1:18001`), calls `docker compose -f <repo>/compose.yaml -p NAME`, so it works from any folder, refuses the project `finsight` unless `--mine` is given (then the person passes `--web http://127.0.0.1:8080 --api http://127.0.0.1:8001`), runs S1 to S7, prints `pass`/`FAIL` per check and a last line `smoke: N of 7`, and exits 1 on any failure. | itself |
| R12 | CI: a new job `Docker app` in `.github/workflows/checks.yml`, `timeout-minutes: 30`: writes `.env` with `POSTGRES_PASSWORD=$(openssl rand -hex 16)` and the four automated `FINSIGHT_*_PORT` values; writes a dummy `backend/.env` and `frontend/.env` holding `CANARY=1` (so R4 is proven in CI too); runs `docker compose -p finsight-smoke --profile app up -d --build --wait --wait-timeout 300`; sets up Python 3.13 and `pip install httpx2==2.18.1`; runs `deploy/smoke.py`; prints `docker compose -p finsight-smoke logs` on failure; always runs `docker compose -p finsight-smoke --profile app down -v`. | CI run on the PR |
| R13 | `docs/deployment.md`: how to run it; each service; ports and how to change them; switching to Ollama or Gemini (`DOCKER_*` keys); `FINSIGHT_API_URL=http://127.0.0.1:8001` to point the MCP server at the Docker API; where data is kept (volumes; `finsight_app` beside the local `finsight`); backup with `docker compose exec db pg_dump -U finsight finsight_app`; updating (pull, `up --build`); that `GEMINI_PRICE_*` is not passed in, so the logged cost inside Docker is 0; the rule that agents use `-p finsight-smoke`; and what is not production-ready (no TLS, no login, one host, nginx resolves `api` once at start so a recreated `api` needs `web` restarted). README links to it. | judge reads |

## Smoke checks (deploy/smoke.py)

Expected values are fixed here, before code. `WEB` and `API` are the two addresses; `P` is the project.

| Id | Check | Expected |
|---|---|---|
| S1 | `GET API/health` and `GET WEB/api/health` | both 200 with `"status": "ok"`, `"database": "ok"`, `"queue": "ok"` |
| S2 | `POST WEB/api/cases` with `{"company_name": "Al Noor Foods LLC", "requested_amount": "250000", "currency": "AED", "loan_months": 36, "interest_rate": "8"}`; upload `samples/1-balance-sheet.pdf`; wait up to 60 s until no document is `queued` or `processing`; `GET WEB/api/cases/{id}/analysis` | upload 202; document `ready`; the ratio whose `name` is `current_ratio` has `value` `"1.10"` (as `evals/end_to_end.py`) |
| S3 | `GET WEB/` and `GET WEB/cases/anything` | both 200, `text/html`, same body, contains `<app-root`; `GET WEB/` has `Cache-Control: no-cache` |
| S4 | Upload 2 MB of zeros as `big.pdf`; then 10,485,761 bytes (10 MiB + 1) of zeros as `huge.pdf`; then 11,010,048 bytes (10.5 MiB) as `huger.pdf`, all through WEB | 422 with detail `The file is not a PDF.`; then 413 with JSON detail `The file is larger than 10 MB.`; then 413 `text/plain` with body `Content Too Large` (the API's request-size limit, `MAX_REQUEST_BYTES`, which shows nginx's 11m let it through; nginx's own 413 is an HTML page) |
| S5 | `GET WEB/api/cases?limit=1` and `GET API/cases?limit=1` | same JSON (a case created between the two reads can make this fail by chance; acceptable) |
| S6 | `docker compose -p P exec -T api id -u`, same for `worker` and `web`; `docker compose -p P exec -T -u 0 api find / -xdev -name '.env*' -not -name '.env.example'`, same for `web` (judged by its output only, not its exit code); `docker inspect -f '{{.Config.User}}'` of the `api` and `web` containers (`docker compose -p P ps -q api`) | `10001`, `10001`, `101`; no file found; `finsight` and `101` |
| S7 | `docker compose -p P exec -T api printenv DATABASE_URL REDIS_URL LLM_PROMPTS_FOLDER` (compared, never printed) | database `finsight_app` on host `db`; Redis `redis://redis:6379/4`; prompts folder empty |

## Edge cases

- No `.env` file: Compose stops with "Copy .env.example to .env and set a password" (the db service's `:?` rule).
- `.env` holds `DATABASE_URL`, `LLM_FALLBACK_PROVIDER`, `OLLAMA_FALLBACK_URL`, `LLM_PROMPTS_FOLDER`, `TRACING`, `LLM_MOCK_MODE` or `PROCESSING_DELAY_SECONDS` for the local setup: none reaches a container (no `env_file`), so all take their code defaults (no backup, tracing off, normal mock).
- `DOCKER_LLM_PROVIDER=gemini` without `GEMINI_API_KEY`: the API and the worker stop at start with the existing settings message; `up --wait` fails; `docs/deployment.md` says to read `docker compose logs api`.
- Migration fails: `api` and `worker` do not start; `up --wait` exits non-zero.
- A second `up` with the same volumes: `migrate` creates nothing and alembic is already at head.
- A port already used: Compose fails clearly; `docs/deployment.md` names the `FINSIGHT_*_PORT` keys.
- An agent runs smoke with `--project finsight`: refused before any request.

## Shared contract

No API, table or frontend code change. New files, plus `compose.yaml`, `.env.example`, CI and docs.

## Out of scope

Performance tests (spec 12c), TLS, login, Kubernetes, publishing images, OCR, running Ollama inside Compose, tracing or a backup model inside Docker, Prometheus/Grafana scraping the containers.

## Evals

Not an AI feature, so its eval is the smoke script (S1 to S7, pass mark 7 of 7), run in CI on every pull request. The existing eval gate must still pass unchanged.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `deploy/smoke.py` | spec | runs and fails (nothing is up); refuses `--project finsight` |
| 1 | `backend/Dockerfile`, `backend/.dockerignore`, `backend/database/create_app_database.py`, `backend/tests/test_create_app_database.py` | 0 | image builds; uid 10001; tests pass |
| 2 | `frontend/Dockerfile`, `frontend/nginx.conf`, `frontend/.dockerignore` | 0 | image builds; runs as 101; serves `index.html` |
| 3 | `compose.yaml`, `.env.example` | 1, 2 | `-p finsight-smoke --profile app up --wait` healthy; smoke 7 of 7 |
| 4 | `.github/workflows/checks.yml` | 3 | CI job green |
| 5 | `docs/deployment.md`, `README.md`, `docs/roadmap.md`, `docs/architecture.md`, tracker, `.claude/agents/worker.md` and `.claude/agents/verifier.md` (the exact smoke command with `-p finsight-smoke` and the moved ports; `down -v` only with `-p finsight-smoke`) | 3 | written |
