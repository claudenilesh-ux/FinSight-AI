# 15b: Ready to go online

- **Status:** Approved (2026-12-25, after one spec check; its findings are applied below)
- **Roadmap item:** Phase 12, deploy (preparation only: no server is chosen, nothing is deployed or bought)
- **Branch:** `feat/15b-ready-to-go-online`

## Goal

FinSight can be put on any rented Linux server with Docker, for a demo with sample companies, with one shared password, a secure (HTTPS) address and automatic database backups. Nothing depends on a hosting company.

## User steps

1. On a server with Docker, with a web address pointing at it: `cp .env.example .env`, set `POSTGRES_PASSWORD`, `SITE_ADDRESS=demo.example.com` and `DEMO_PASSWORD`.
2. `docker compose --profile app --profile online up -d --build --wait`.
3. Open `https://demo.example.com`: the browser asks for the user (`demo`) and the password, then shows FinSight.
4. A backup is made at once and then every day in `backups/`. `sh deploy/online/restore.sh backups/<file>` brings one back.

Without `--profile online` everything stays as today.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **HTTPS** (`https` service, `caddy:2.11.9`, profile `online`). Caddy listens on ports 80 and 443 of all addresses, gets and renews a free certificate for `SITE_ADDRESS` by itself, sends plain HTTP to HTTPS, and passes requests to `web`. Certificates live in the volume `caddy-data`. With `SITE_ADDRESS=localhost` it makes its own test certificate, so all of this is tested without a server. All other ports stay on 127.0.0.1. HTTP/3 and Caddy's admin address are off. `ONLINE_HTTP_PORT` and `ONLINE_HTTPS_PORT` change the host ports for tests. | online check O1, O2 |
| R2 | **Shared password.** Every address, also `/api/`, needs the user `DEMO_USER` (default `demo`) and `DEMO_PASSWORD`. The start script `deploy/online/start-https.sh` hashes the password (through standard input, never as an argument) and gives Caddy only the hash (bcrypt, cost 10); the password is never logged. The container gets at most one CPU, so guessing cannot take the whole server. | O3: no password, a wrong password and a wrong user give 401 for the page, `/api/health` and `/api/cases`; the right one gives 200; the log does not hold the password |
| R3 | **Refuses to start unsafely.** One clear line and exit code 1 when: `SITE_ADDRESS` is empty or is not a plain host name (letters, digits, `.` and `-`; so no `http://`, port or path), `DEMO_PASSWORD` is empty, shorter than 12 characters or longer than 72 bytes (bcrypt's limit), or `DEMO_USER` has other characters than letters, digits, `.`, `_`, `-`. `compose.yaml` uses `:-`, never `:?`, so the other profiles work without these keys. | O4: each refusal, with its message |
| R4 | **Visitor's address.** Behind Caddy, nginx sees Caddy's address, so the rate limits would count all visitors as one. nginx gets a second port, 8081, not published and used only by Caddy, that takes the visitor's address from the header Caddy writes. Port 8080 never trusts such a header. Caddy replaces any header a visitor sends. (The API still sees only nginx, so `TRUSTED_PROXIES` stays `web`.) | O5: through HTTPS, requests with different made-up `X-Forwarded-For` values count as one visitor, and a second visitor still has their own limit; port 8080 is in smoke check S9 |
| R5 | **Safety headers and blocked pages.** HSTS (30 days), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, no `Server`. A changing request (not GET, HEAD or OPTIONS) whose `Sec-Fetch-Site` header is there and is not `same-origin` or `none` gets 403, because browsers send the shared password by themselves. `/api/metrics` gives 404 through nginx (both ports): it is for Prometheus only. | O6 |
| R6 | **Streaming and uploads still work** through Caddy: answers arrive in parts, a file just over 10 MB gets the API's own message. | O7 |
| R7 | **Backups** (`backup` service, the same image as `db`, profile `online`). `deploy/online/backup.sh` writes `finsight_app-YYYYMMDD-HHMMSS.dump` (`pg_dump -Fc`, UTC time) into `BACKUP_FOLDER` (default `./backups`, git-ignored): first `unfinished.part`; `pg_dump` must end without an error and `pg_restore -f /dev/null` must read all of it (`--list` reads only the start and accepts a cut-off file); then it gets its name, so a half-written file never looks like a backup. Readable by the owner only. A new one is made when the newest is `BACKUP_EVERY_HOURS` old (default 24, 1 to 168), so a restart does not add one. Only after a good backup are the oldest beyond `BACKUP_KEEP` (default 14, 1 to 365) deleted, and only files with exactly that name pattern. A failure logs one line and is tried again after 5 minutes. | O8, `test_backup_script.py` for the names and the values |
| R8 | **Health.** The container is healthy while the newest backup is younger than `BACKUP_EVERY_HOURS` + 1 hour, so `up --wait` proves the first backup and `docker compose ps` shows when backups have stopped. | O8 |
| R9 | **Restore** `deploy/online/restore.sh FILE`. It prints the project it works on (`COMPOSE_PROJECT_NAME`, else `finsight`) and reads the file inside a `backup` container, so it does not matter who owns it. Steps: check the whole file; stop `api`, `worker` and `backup`; drop a leftover `finsight_restore`; load the file into a new `finsight_restore`; bring its tables up to date there; rename the current database to `finsight_before_<time>` and the new one to `finsight_app` **in one transaction**, so there is never a moment without a `finsight_app` (`migrate` would create an empty one); empty Redis database 4 (jobs and saved results from after the backup); start `api`, `worker` and `backup`, all three, also when one of them did not run before. Any failure before the rename leaves the current database untouched. The services start again on every way out, also after Ctrl-C or a lost connection, and a failure ends with exit code 1. The old database is kept; the script prints how to remove it. | O9: create a case, back up, create a second case, restore: only the first is there, its document and ratios work, and the old database still exists; a cut-off file changes nothing; a leftover `finsight_restore` does not get in the way; a failed update of the tables changes nothing. The check always sets its own project and ports |
| R10 | **A server that restarts.** `db` and `redis` get `restart: unless-stopped`, as the app services have, so the app comes back after a reboot. nginx looks up `api` again by itself when the container is replaced (`resolve` with Docker's DNS), so an update never needs a manual restart of `web`. Container logs of the app are limited to 3 files of 10 MB each. | O10: recreate `api`; the web address answers again within 30 s with no restart of `web` |
| R11 | **Guide** in `docs/deployment.md`: what to rent (size, not a company), the web address, the steps, updates, restore, copying backups to another computer (with a command that works for a normal user, as the files belong to root), always giving both profiles for `up` and `down`, how to change the password, and the limits: one shared password means no separate users, backups on the same server do not survive losing the server, sample companies only, not for real client documents. | review |

## Edge cases

- The password has spaces, quotes, `$` or `#`: `.env` needs single quotes; documented, and tested with one such password.
- The web address does not point at the server yet: Caddy keeps trying; `docs/deployment.md` says how to see it.
- The disk is full: the backup fails, the old ones stay, the container turns unhealthy.
- Only one backup exists and `BACKUP_KEEP=1`: the new one is complete before the old one is deleted.

## Shared contract

New `.env` keys: `SITE_ADDRESS`, `DEMO_USER`, `DEMO_PASSWORD`, `BACKUP_FOLDER`, `BACKUP_EVERY_HOURS`, `BACKUP_KEEP`, `ONLINE_HTTP_PORT`, `ONLINE_HTTPS_PORT`. No API or table change.

## Out of scope

Choosing or paying for a server, a real deployment, separate logins, backups to another place, monitoring that sends a message, the MCP server and Prometheus through the public address.

## Evals

`deploy/online_check.py` (O1 to O10) runs against the automated project `finsight-smoke` with `SITE_ADDRESS=localhost`, on its own ports, and refuses every other project. CI runs it after the smoke and performance checks. Expected: `online: 10 of 10`.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `deploy/online/Caddyfile`, `deploy/online/start-https.sh`, `frontend/nginx.conf`, `frontend/Dockerfile`, `compose.yaml` | 15a | R1 to R6, R10 |
| 2 | `deploy/online/backup.sh`, `deploy/online/restore.sh`, `.gitignore` | 1 (`compose.yaml`) | R7 to R9 |
| 3 | `deploy/online_check.py`, `deploy/tests/`, `.github/workflows/checks.yml` | 1, 2 | 10 of 10 |
| 4 | `.env.example`, `docs/deployment.md`, `README.md`, tracker | 1 to 3 | R11 |

## Result

Built and tested in Docker; nothing is deployed. `deploy/online_check.py`: 10 of 10. The one build verifier round found three serious problems, all fixed and now part of the checks: a lost connection during a restore left the app stopped; a restore could not start the app again after Docker's clean-up command; the guide's commands with only `--profile online` were refused by Docker. Also fixed: the safety headers were missing on the "wrong password" answer, search questions could reach Caddy's log, and the online checks could have renamed your own backups. It found no way round the password, the block of other websites or the visitor's address. Known gaps are in the tracker.
