# 15c: Search sorting in Docker

- **Status:** Approved (2026-12-25, after one spec check; its findings are applied below)
- **Roadmap item:** Phase 6 follow-up: spec 06b left `cross_encoder` inside Docker out of scope
- **Branch:** `feat/15c-reranker-in-docker`

## Goal

The free local model that puts the best search results first (spec 06b) also works in the Docker app, so a demo on a server searches as well as the Mac does.

## User steps

1. Once: `docker compose --profile app run --build --rm --no-deps api python -m ai.reranker_download` (about 80 MB from Hugging Face, kept in a Docker volume).
2. Set `DOCKER_RERANKER=cross_encoder` in `.env` and start the app again. Searches and answers use the sorted order.

Without these steps nothing changes: the default stays `none`.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `compose.yaml` gives `api` and `worker` `RERANKER` from `DOCKER_RERANKER` (default `none`), `RERANKER_MODEL`, and `RERANKER_CACHE_FOLDER=/models/reranker`, which is the new volume `reranker-model`. `RERANKER` itself in `.env` is still for the local start only. A wrong value stops the start with the settings message. | smoke S7 also compares these values |
| R2 | The image creates `/models/reranker` owned by the app's normal user, so the download works without root. Hugging Face's own working files go to the same volume (`HF_HOME`), because this user has no home folder; its usage statistics are switched off. | smoke S12: the app user can write there |
| R3 | A search never downloads anything (unchanged, `local_files_only`). With `cross_encoder` and no model, search answers in the normal order with `reranker_failed: true`. | a Docker run with an empty volume |
| R4 | The model stays after `down`, a rebuild and an update. It is loaded once in each API process and in the worker, on its first search. | second container finds it |
| R5 | A real run on Nilesh's Mac: download, one search with `"reranker": "cross_encoder"`, `reranker_failed` false and a score on each result, the time of the first and second search, and the memory of `api` and `worker`. Hugging Face is blocked in the cloud container, and CI never downloads the model (rule of 06b). | the numbers in the tracker |
| R6 | Docs: `docs/deployment.md`, `.env.example` (removes "Not available inside Docker"), README, tracker. The guide says how much memory each API process adds. | review |

## Edge cases

- The first search of a process takes longer than `RERANK_TIMEOUT_SECONDS`: it keeps the normal order with `reranker_failed`, the next ones are sorted (as 06b).
- `docker compose down -v` deletes the model too; run step 1 again.

## Shared contract

New `.env` key `DOCKER_RERANKER`. No API or table change.

## Out of scope

Another model, downloading by itself at start, the model inside the image, a warm-up at start.

## Evals

| Suite | Case | Expected result |
|---|---|---|
| Smoke | S12, S7 | pass |
| Docker, by hand | `DOCKER_RERANKER=lexical` | search shows `"reranker": "lexical"` and scores |
| Docker, by hand | `cross_encoder`, empty volume | 200, `reranker_failed: true` |
| Mac | R5 | recorded |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `compose.yaml`, `backend/Dockerfile`, `backend/ai/reranker_download.py` (its last line also names `DOCKER_RERANKER`), `deploy/smoke.py`, docs | 15b | R1 to R6 |

## Result

Built. In the real Docker app: smoke 12 of 12; `lexical` gives scores; `cross_encoder` without the model answers 200 in the normal order with `reranker_failed: true`; a wrong value stops the API with its message. The build verifier ran the real download and search code against a stand-in for Hugging Face with a tiny model: it works as the normal user, stays after `down`, and a search needs no network. Its findings are fixed (the smoke check failed once the feature was switched on; two settings were missing in Docker or its guide). R5 and the memory number of R6: run on Nilesh's Mac with the real model (2026-12-25), `reranker_failed` false; the times and memory are in `docs/deployment.md`.
