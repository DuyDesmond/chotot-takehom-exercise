# AI Usage Notes

## How Work Was Divided

I used an AI coding assistant throughout this exercise while owning the architectural decisions and policy trade-offs:

- **Human-owned:** Selecting Python + FastAPI + PostgreSQL, resolving the deliberate rule contradictions (`R1 > R4`, `R5 > R4`, optional `Idempotency-Key` header), and structuring work into 6 reviewable milestones.
- **Delegated to AI:** Auditing `BRIEF.md` against `openapi.yaml` and `seed/`, scaffolding modules and SQL queries, writing unit and PostgreSQL concurrency tests, and drafting documentation.

### Milestones

1. **Domain & Rules:** Project config, `AGENTS.md`, pure domain models, canonical hashing, R1–R5 rule engine, and unit tests.
2. **Ports & Persistence:** Storage/queue/catalog interfaces, JSON seed loader, and PostgreSQL store + `SKIP LOCKED` job queue adapter.
3. **Application & Worker:** `ListingService`, `ModerationWorker` (retry/backoff, lease expiry, graceful shutdown), and in-memory unit tests.
4. **HTTP API & Probes:** FastAPI routes, OpenAPI schemas, custom `400`/`422`/`409`/`404` handlers, `/livez` & `/readyz`, and `TestClient` tests.
5. **Containerization & Integration Tests:** `Dockerfile`, `compose.yaml`, `compose.test.yaml`, `Makefile`, and PostgreSQL concurrency race tests.
6. **Documentation & Verification:** `ASSUMPTIONS.md`, `ARCHITECTURE.md`, `AI-NOTES.md`, `README.md`, and live `make run` / `PORT=8081` smoke testing.

## Where the Model Was Wrong and How It Was Caught

1. **Eager Postgres import broke decoupled unit tests:** In Milestone 4, `create_app()` imported `PostgresStore` at module import time even when callers injected an in-memory fake store. Running `pytest tests/unit` on a host without `psycopg` installed immediately failed collection (`ModuleNotFoundError: No module named 'psycopg'`). Fixed by moving the `PostgresStore` import lazily inside `lifespan` when no store is injected.
2. **Overly strict Pydantic schema (`extra="forbid"`):** The model initially added `ConfigDict(extra="forbid")` to `ListingRequestSchema` and `HumanDecisionRequestSchema`. Reviewing against `openapi.yaml` showed `additionalProperties: false` is not specified; relaxed to avoid rejecting additive client fields with `400`.
3. **Cross-platform `Makefile` bug on Windows:** The first `Makefile` used POSIX-only `@set +e;` and `trap` unconditionally. Running `make test` under Windows GNU Make (`cmd.exe`) exited `0` silently with no output, and the initial Windows fix expanded `%ERRORLEVEL%` at parse time instead of runtime. Fixed by branching on `OS=Windows_NT` with `cmd /V:ON` and `!ERRORLEVEL!`, while keeping clean POSIX `/bin/sh` recipes for Linux/macOS.
4. **Container test import path:** Inside Docker, `make test` failed collection because `tests/unit/test_api.py` imported from `tests.unit.test_application` while `pyproject.toml` only had `pythonpath = ["src"]`. Fixed by setting `pythonpath = ["src", "."]`, after which all 35 tests passed in 1.82s.

## Path Reconsidered / Abandoned

We evaluated two simpler/more complex infrastructure paths before coding:

- **Redis/Kafka + Postgres:** Rejected upfront (YAGNI) — adds cold-start Docker pull time and introduces a dual-write consistency gap unless paired with an outbox table anyway.
- **SQLite WAL (single container):** Seriously considered for minimal operational footprint, but rejected in favor of PostgreSQL 16 (`postgres:16-alpine`) so idempotency, `SKIP LOCKED` job claiming, and multi-worker phase commits work identically to a multi-instance production topology.
