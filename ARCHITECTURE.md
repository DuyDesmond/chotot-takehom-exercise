# Architecture — Listing Moderation Service

## 1. High-Level Overview

The service decouples HTTP submission from asynchronous rule evaluation using a single PostgreSQL 16 database for both transactional listing state and a durable job queue.

```
                  ┌──────────────────────────────────────┐
                  │         FastAPI HTTP API             │
  Client ────────►│  /v1/listings, /decision, /livez,    │
                  │  /readyz                             │
                  └──────────────────┬───────────────────┘
                                     │ (ListingService)
                                     ▼
                  ┌──────────────────────────────────────┐
                  │           PostgreSQL 16              │
                  │  • listings (state + idempotency)    │
                  │  • moderation_jobs (SKIP LOCKED)     │
                  └──────────────────▲───────────────────┘
                                     │ (ModerationWorker pool)
                                     │
                  ┌──────────────────┴───────────────────┐
                  │     Pure Domain Rule Engine          │
                  │  R1 (keywords), R2 (price), R3 (dup) │
                  │  R4 (trusted), R5 (unverified)       │
                  └──────────────────────────────────────┘
```

---

## 2. Module Boundaries

The codebase follows a ports-and-adapters (hexagonal) layout under `src/moderation/`:

| Layer | Path | Responsibility | Dependencies |
|---|---|---|---|
| **Domain** | `domain/` | Models, enums, canonical request/duplicate hashing, and pure rule engine (R1–R5). Zero I/O. | Stdlib only |
| **Ports** | `ports/` | Abstract interfaces (`ListingStore`, `JobQueue`, `SeedCatalog`). | `domain/` |
| **Application** | `application/` | `ListingService` (use cases) and `ModerationWorker` (polling loop, retry/backoff, graceful shutdown). | `domain/`, `ports/` |
| **Adapters** | `adapters/postgres/`, `adapters/seed/` | `PostgresStore` (`psycopg_pool` + SQL) and `JsonSeedCatalog` (`pathlib` startup loader). | `domain/`, `ports/`, `psycopg` |
| **API** | `api/` | FastAPI routes, Pydantic schemas matching `openapi.yaml`, custom error handlers (`400` vs `422`), lifespan. | `application/`, `api/` |

**Why this boundary:** Business rules and orchestration are unit-tested in milliseconds with an in-memory fake store (`tests/unit/`), while real database concurrency invariants are verified against PostgreSQL (`tests/integration/`).

---

## 3. Storage & Messaging Choice: Why PostgreSQL Only

Rather than introducing Redis, RabbitMQ, or Kafka alongside a database, PostgreSQL 16 serves as both the system of record and the async job queue:

1. **Zero dual-write window:** `POST /v1/listings` inserts into `listings` and `moderation_jobs` in **one ACID transaction**. A crash can never leave an accepted `pending` listing without a queued job.
2. **Database-enforced idempotency:** `listings.idempotency_key` has a `UNIQUE` index. Concurrent retries execute `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING`; losers wait on the index under `READ COMMITTED`, then compare `request_hash` to return `200` (exact replay) or `409` (payload conflict).
3. **Atomic phase commits (at-most-one result per phase):**
   - **Phase 1 (Automated):** `UPDATE listings SET status = ..., decided_at = NOW(), decision = ... WHERE id = $1 AND status = 'pending'` in the same transaction that marks the job `completed`. If `rowcount == 0`, a stale worker attempt safely no-ops and cannot overwrite an earlier automated result or a subsequent human resolution.
   - **Phase 2 (Human):** `UPDATE listings ... WHERE id = $1 AND status = 'needs_human' RETURNING ...`. Concurrent moderators race on the row lock; exactly one gets `200` and all losers get `409`.
4. **Multi-worker durable queue without a broker:** Workers claim jobs via `SELECT ... FOR UPDATE SKIP LOCKED` with a visibility lease (`locked_until`).
5. **Cold-start budget:** Pulling `postgres:16-alpine` and building `python:3.12-slim` stays well inside the 180-second `make run` budget.

---

## 4. Retry, Recovery & Failure Handling

- **Transient failure before commit:** If evaluation fails with an exception, the worker reschedules the job (`status = 'queued'`) with exponential backoff (`base * 2^(attempt - 1)`), recording `last_error`.
- **Worker crash mid-evaluation:** Claimed jobs carry a 30-second lease (`locked_until`). If a worker dies without committing, another worker reclaims the job once `locked_until < NOW()`.
- **Exhausted attempts:** Once `attempts >= max_attempts` (default `5`), the job transitions to `status = 'failed'` with `last_error` persisted and an error logged for operator attention. Because `commit_automated_decision` is conditional on `status = 'pending'`, repeated attempts never violate the at-most-one commit guarantee.

---

## 5. Restart Durability & Supported Topology

- **Worker restart:** All queued/in-flight jobs and listings live in PostgreSQL. In-flight jobs whose worker stopped mid-flight are reclaimed automatically after lease expiry; queued jobs resume immediately.
- **Full process restart:** All listings, idempotency keys, committed decisions, and pending jobs survive API container restarts (and survive database restarts when backed by a persistent volume).
- **Supported topology:** Horizontally scalable across multiple stateless API/worker instances sharing a single PostgreSQL primary. No in-process locks or local state are relied upon for correctness.

---

## 6. Health Probes (`/livez` and `/readyz`)

- **`GET /livez` (Liveness):** Returns `200 {"status": "ok"}` whenever the FastAPI/Uvicorn process is able to serve HTTP requests. Does **not** depend on PostgreSQL so transient DB blips do not trigger unnecessary container restart loops.
- **`GET /readyz` (Readiness):** Returns `200 {"status": "ok"}` only when both:
  1. PostgreSQL answers `SELECT 1` within 2 seconds (`store.ping()`), and
  2. All background `ModerationWorker` threads are running and not shutting down (`worker.is_healthy()`).
  Otherwise returns `503 {"status": "unavailable"}`.

---

## 7. What We Would Change First in Production

1. **Separate API and worker deployments:** Run `ModerationWorker` in its own scaled deployment so heavy moderation workloads (e.g., ML/image checks) cannot starve HTTP latency or connection pools.
2. **Replace table polling with transactional outbox + broker (or `LISTEN/NOTIFY`):** At high write throughput, polling `moderation_jobs` increases vacuum/bloat pressure on Postgres; an outbox relay to Kafka/SQS keeps the atomic enqueue guarantee while scaling consumption independently.
3. **Append-only `moderation_events` audit log:** Record every automated evaluation, retry, and human decision immutably rather than overwriting `listings.decision` on human resolution.
4. **Schema migrations (Alembic):** Replace startup `CREATE TABLE IF NOT EXISTS` DDL with versioned, CI-gated migrations.
5. **Dynamic seed/rule management & observability:** Move sellers, categories, and banned keywords from static JSON files into cached database tables/services, and add structured JSON logs, Prometheus metrics (queue depth, job latency, failed jobs), and OpenTelemetry tracing.
6. **Listing expiry job:** Add a scheduled job to transition `published` listings to `expired` once a category-specific TTL policy is defined.
