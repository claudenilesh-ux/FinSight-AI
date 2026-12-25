# Run FinSight with Docker (spec 12b)

This runs the whole app (database, Redis, API, worker and web app) with one command. It is for trying FinSight and for demos, on your own computer or online with one shared password ([Put it online](#put-it-online-spec-15b)); it is **not ready for real client documents** (see the end).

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
| `https` (profile `online`) | Caddy: HTTPS and the shared password, then `web` | `80` and `443`, open to everyone |
| `backup` (profile `online`) | a database backup every day | none |

`api` and `worker` start only after `migrate` has finished without an error, and `web` only once `api` answers `/health`. All ports of the `app` profile listen on 127.0.0.1 only. To change one (for example when 8080 is taken), set `FINSIGHT_WEB_PORT`, `FINSIGHT_API_PORT`, `FINSIGHT_DB_PORT` or `FINSIGHT_REDIS_PORT` in `.env`.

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
| `DOCKER_RERANKER` | `none` | `cross_encoder` puts the best search results first with a free local model (see below) |
| `RERANKER_MODEL`, `RERANK_TIMEOUT_SECONDS` | empty, `10` | the sorting model (empty: the usual one; another one needs its own download) and the most seconds one sorting may take. The local start uses the same two keys |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | empty | needed for `gemini` |
| `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_UPLOADS_PER_MINUTE`, `RATE_LIMIT_AI_PER_MINUTE` | `300`, `60`, `20` | the most requests one address may send in a minute; empty means no limit |
| `API_PROCESSES` | `2` | how many API processes answer requests, 1 to 4; about one per CPU, each about 120 MB of memory |
| `ANALYSIS_CACHE` | `on` | keeps a case's calculated ratios until a document changes; `off` works them out every time |
| `TRUSTED_PROXIES` | `web` | the proxies whose `X-Forwarded-For` header the API believes |

With `gemini` and no key, the API and the worker stop at start with the settings message; `up --wait` then fails, and `docker compose logs api` shows why. The Gemini price keys are not passed in, so the logged cost inside Docker is 0. Text sent to Gemini leaves this computer: use the sample files only.

Changing the embedding provider changes the vectors, so upload the documents again afterwards.

Tracing, a backup model and Prometheus scraping are not set up inside Docker.

## Better search order (spec 15c)

A small free model can sort the search results, so the passages that really answer a question come first. Download it once (88 MB, from Hugging Face):

```bash
docker compose --profile app run --build --rm --no-deps api python -m ai.reranker_download
```

Then set `DOCKER_RERANKER=cross_encoder` in `.env` and run the usual start command. The model is kept in the Docker volume `reranker-model`, so it stays after `down` and an update (`down -v` deletes it). It runs inside the containers: nothing is sent anywhere, and a search never downloads anything.

Each API process and the worker load the model on their first search, so that search is slower and each of them needs more memory. Measured on Nilesh's Mac (2026-12-25, 2 API processes, 3 sample documents):

| | Before | With the model in use |
|---|---|---|
| Memory of `api` (both processes together) | 240 MiB | 632 MiB after 12 searches |
| Memory of `worker` | 338 MiB | 490 MiB after a review |
| One search | | 2.7 s the first time, then 0.9 to 1.8 s |

So plan about 200 MiB more for each API process. With one document a search took about 0.2 s, once 3.3 s (the cause is not known). If the model is missing or too slow, search still answers in the normal order, with `"reranker_failed": true`.

## Rate limits (spec 14a)

One address may send 300 requests a minute, 60 uploads and 20 AI requests (questions, explanations, memo runs, reviews). Above that the API answers 429 with `Retry-After`. The counts are in Redis, so several API processes share them; without Redis there is no limit.

The API sees every request coming from nginx, so nginx adds the address it really saw to `X-Forwarded-For`, and the API believes that header only from `TRUSTED_PROXIES`. With the `online` profile, Caddy stands in front of nginx. It uses nginx's port 8081, which is not published and takes the visitor's address from the header Caddy writes, so `TRUSTED_PROXIES` stays as it is. **With a proxy of your own** in front of port 8080, add it as nginx sees it (`TRUSTED_PROXIES=web,my-proxy`); otherwise all visitors count as that one proxy and share its limit.

## Put it online (spec 15b)

The profile `online` adds two parts: `https` (Caddy: a secure address and one shared password) and `backup` (a database backup every day). It works on any Linux server with Docker; nothing depends on a hosting company. **Use sample companies only.**

What you need:

- a Linux server with Docker and its compose plugin, 2 CPUs, 4 GB of memory and 40 GB of disk, with ports 80 and 443 open to everyone and all other ports closed except SSH,
- a web address (such as `demo.example.com`) whose DNS record (type A) points at the server. Do not add an AAAA (IPv6) record: Docker can hide the addresses of IPv6 visitors, and they would then share one rate limit.

Steps on the server:

```bash
git clone https://github.com/claudenilesh-ux/FinSight-AI.git && cd FinSight-AI
cp .env.example .env
nano .env        # set POSTGRES_PASSWORD, SITE_ADDRESS and DEMO_PASSWORD
docker compose --profile app --profile online up -d --build --wait
```

Open `https://demo.example.com`. The browser asks for the user (`demo`) and the password.

- `SITE_ADDRESS` is only the host name: no `https://`, port or path. The certificate is free and renews itself.
- `DEMO_PASSWORD` has 12 to 72 characters. Put it in single quotes when it has spaces, quotes, `$` or `#`: `DEMO_PASSWORD='two words $5'`.
- **Always give both profiles**, in every command. With `--profile app` alone, `down` leaves `https` and `backup` running, and with `--profile online` alone Docker refuses the command.
- The page does not open? `docker compose --profile app --profile online logs https` shows why. Most often the web address does not point at the server yet; Caddy tries again by itself.
- To change the password, edit `.env` and run the `up` command again.
- To update: `git pull`, then the `up` command again, then `docker compose --profile app --profile online restart https backup` (Docker does not notice changes in the files these two read).

### Backups

A backup is made at the first start and then every 24 hours, in `backups/` (`finsight_app-20261225-103000.dump`, UTC time). The newest 14 are kept. `docker compose --profile app --profile online ps backup` says `unhealthy` when backups have stopped, and `docker compose --profile app --profile online logs backup` says why.

**Copy them to another computer now and then**: backups on the server are lost together with the server. The files belong to root, so on your own computer:

```bash
ssh you@demo.example.com 'cd FinSight-AI && sudo tar -c backups' | tar -x
```

(`sudo` must not ask for a password for this; otherwise make the archive on the server first and copy it with `scp`.)

To bring one back:

```bash
sh deploy/online/restore.sh backups/finsight_app-20261225-103000.dump
```

It loads the backup next to the current database and changes the two only when that worked. The app is away for a short time, and starts again also when the restore fails or your connection breaks. The file must be in the backup folder. The old database is kept, and the last line says how to remove it.

### What it does not do

- One shared password: no separate users, and the History tab cannot say who did something.
- No protection against an attack from many computers, and no message to you when something stops.
- With `DOCKER_LLM_PROVIDER=gemini`, everybody with the password uses your key. The limits are 20 AI requests a minute for each visitor and a daily token budget for each case.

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
python deploy/smoke.py                       # 12 checks; "smoke: 12 of 12"
docker compose -p finsight-smoke --profile app down -v
```

`deploy/online_check.py` checks the online part the same way, with a test certificate for `localhost` (10 checks; the settings it needs are at the top of the file). It replaces the database while testing a restore, so it works only on the project `finsight-smoke`.

The higher `RATE_LIMIT_PER_MINUTE` is for `deploy/perf.py`, which sends hundreds of requests at once from one address.

`deploy/smoke.py` refuses the project `finsight` unless `--mine` is given. A person checking their own setup runs `python deploy/smoke.py --mine --project finsight --web http://127.0.0.1:8080 --api http://127.0.0.1:8001` (it creates two cases, and its last check uses up the AI requests of that minute).

CI runs the same steps in the job "Docker app" on every pull request, then a short performance run against its budgets (`python deploy/perf.py --quick`; see [performance.md](performance.md)) and the online checks.

## Not ready for real client documents

- Without the `online` profile there is no HTTPS and no password: anyone who can reach the ports can use the app. The ports listen on 127.0.0.1 only for that reason. With it there is one shared password, not a login for each person.
- The rate limits count by address: people behind one office address share a limit, and an attack from many addresses is not stopped.
- One computer: no scaling, no load balancer, no managed database.
- Images are built locally, not published to a registry.
