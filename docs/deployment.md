# Run FinSight with Docker (spec 12b)

This runs the whole app (database, Redis, API, worker and web app) with one command. It is for trying FinSight and for demos on one computer; it is **not production-ready** (see the end).

## Start and stop

```bash
cp .env.example .env              # once; set POSTGRES_PASSWORD (letters and digits only)
docker compose --profile app up -d --build --wait
```

Open http://localhost:8080. Create a case and upload `samples/1-balance-sheet.pdf`: the ratios appear after a few seconds.

```bash
docker compose --profile app down     # stops it; the data stays
```

A plain `docker compose up -d --wait` (without `--profile app`) still starts only the database and Redis, for the local setup where the API and the worker run from the venv (README, "Run locally").

## The services

| Service | What it does | Port on this computer |
|---|---|---|
| `db` | PostgreSQL 17 with pgvector | `127.0.0.1:5433` |
| `redis` | the job queue | `127.0.0.1:6379` |
| `migrate` | runs once: creates the database `finsight_app` if it is missing, then `alembic upgrade head` | none |
| `api` | the FastAPI app (`start_api.py` starts `uvicorn` with 2 processes, no access log) | `127.0.0.1:8001` |
| `worker` | reads pages, builds the search index, runs the agents (`arq worker.WorkerSettings`) | none |
| `web` | nginx serving the Angular app; `/api/` goes to `api` | `127.0.0.1:8080` |

`api` and `worker` start only after `migrate` has finished without an error, and `web` only once `api` answers `/health`. All ports listen on 127.0.0.1 only. To change one (for example when 8080 is taken), set `FINSIGHT_WEB_PORT`, `FINSIGHT_API_PORT`, `FINSIGHT_DB_PORT` or `FINSIGHT_REDIS_PORT` in `.env`.

Both images run as a normal user (`finsight`, uid 10001, for the backend; `nginx`, uid 101, for the web), and neither holds a `.env` file.

## Its own data

The Docker app keeps its data in the database **`finsight_app`** and Redis database **4**. The local venv setup uses `finsight` and Redis database 0 on the same servers. So the two never share cases, documents or jobs.

Data lives in the Docker volumes `db-data` and `redis-data`, so it survives `down` and a rebuild. `down -v` deletes it.

Backup and restore:

```bash
docker compose exec db pg_dump -U finsight finsight_app > finsight_app.sql
docker compose exec -T db psql -U finsight finsight_app < finsight_app.sql
```

## Settings

The containers do **not** read `.env` as a whole. They get only the keys listed in `compose.yaml`; every other setting takes its default. This keeps local values (a `127.0.0.1` address, a prompts folder, a test mode, a backup model) out of the containers.

| Key in `.env` | Default | Use |
|---|---|---|
| `DOCKER_LLM_PROVIDER` | `mock` | `ollama` or `gemini` for a real model |
| `DOCKER_EMBEDDING_PROVIDER` | `mock` | `ollama` for real embeddings |
| `DOCKER_OLLAMA_URL` | `http://host.docker.internal:11434` | Ollama running on this computer, as the containers see it |
| `OLLAMA_MODEL`, `OLLAMA_EMBED_MODEL` | `llama3.2:3b`, `nomic-embed-text` | the Ollama models |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | empty | needed for `gemini` |
| `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_UPLOADS_PER_MINUTE`, `RATE_LIMIT_AI_PER_MINUTE` | `300`, `60`, `20` | the most requests one address may send in a minute; empty means no limit |
| `API_PROCESSES` | `2` | how many API processes answer requests, 1 to 4; about one per CPU, each about 120 MB of memory |
| `ANALYSIS_CACHE` | `on` | keeps a case's calculated ratios until a document changes; `off` works them out every time |
| `TRUSTED_PROXIES` | `web` | the proxies whose `X-Forwarded-For` header the API believes |

With `gemini` and no key, the API and the worker stop at start with the settings message; `up --wait` then fails, and `docker compose logs api` shows why. The Gemini price keys are not passed in, so the logged cost inside Docker is 0. Text sent to Gemini leaves this computer: use the sample files only.

Changing the embedding provider changes the vectors, so upload the documents again afterwards.

Tracing, a backup model and Prometheus scraping are not set up inside Docker.

## Rate limits (spec 14a)

One address may send 300 requests a minute, 60 uploads and 20 AI requests (questions, explanations, memo runs, reviews). Above that the API answers 429 with `Retry-After`. The counts are in Redis, so several API processes share them; without Redis there is no limit.

The API sees every request coming from nginx, so nginx adds the address it really saw to `X-Forwarded-For`, and the API believes that header only from `TRUSTED_PROXIES`. **With another proxy in front of nginx** (for HTTPS), add the address or name of that proxy, as nginx sees it: `TRUSTED_PROXIES=web,caddy`. Without it, all visitors count as that one proxy and share its limit.

## The MCP server and the Docker API

To point the MCP server (README, "Use FinSight from Claude Desktop") at the Docker app, set `FINSIGHT_API_URL=http://127.0.0.1:8001`.

## Update

```bash
git pull
docker compose --profile app up -d --build --wait
```

`migrate` runs again and brings the tables up to date.

## Automated runs (agents and CI)

Agents and CI never use the default project `finsight`, and never run `down -v` on it. They use their own project and ports:

```bash
FINSIGHT_DB_PORT=15433 FINSIGHT_REDIS_PORT=16379 FINSIGHT_WEB_PORT=18080 FINSIGHT_API_PORT=18001 RATE_LIMIT_PER_MINUTE=100000 \
  docker compose -p finsight-smoke --profile app up -d --build --wait
python deploy/smoke.py                       # 11 checks; "smoke: 11 of 11"
docker compose -p finsight-smoke --profile app down -v
```

The higher `RATE_LIMIT_PER_MINUTE` is for `deploy/perf.py`, which sends hundreds of requests at once from one address.

`deploy/smoke.py` refuses the project `finsight` unless `--mine` is given. A person checking their own setup runs `python deploy/smoke.py --mine --project finsight --web http://127.0.0.1:8080 --api http://127.0.0.1:8001` (it creates two cases, and its last check uses up the AI requests of that minute).

CI runs the same steps in the job "Docker app" on every pull request, then a short performance run against its budgets (`python deploy/perf.py --quick`; see [performance.md](performance.md)).

## Not production-ready

- No TLS and no login: anyone who can reach the ports can use the app. The ports listen on 127.0.0.1 only for that reason.
- The rate limits count by address: people behind one office address share a limit, and an attack from many addresses is not stopped.
- One computer: no scaling, no load balancer, no managed database.
- nginx looks up the `api` container's address once, when it starts. If `api` is recreated, restart `web` too (`docker compose --profile app restart web`).
- Images are built locally, not published to a registry.
