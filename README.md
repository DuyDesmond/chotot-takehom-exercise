# Listing Moderation Service

Asynchronous HTTP service that accepts classified listings, evaluates moderation rules (R1–R5) in background workers backed by PostgreSQL, and supports human moderator resolution.

## Prerequisites

- **Docker** (with Docker Compose v2)
- **GNU Make**
- **curl** (for manual API checks)

No host Python toolchain is required — `make run` and `make test` run everything inside Docker.

## Quickstart

### Start the service

```bash
make run
```

This builds the image, starts PostgreSQL 16 and the API in the foreground, and listens on `http://localhost:8080`. Stop with `Ctrl+C` (containers are torn down automatically).

To bind a different host port:

```bash
PORT=8081 make run
```

### Run the test suite

```bash
make test
```

Runs all unit tests and real PostgreSQL integration/concurrency tests in an isolated Docker Compose project (`listing-moderation-test`) with no port conflict against `make run`, cleans up containers and volumes on exit, and exits nonzero on failure.

## Example API Usage

```bash
# Health probes
curl -s http://localhost:8080/livez
curl -s http://localhost:8080/readyz

# Submit a listing (returns 202 Accepted with status=pending)
curl -i -X POST http://localhost:8080/v1/listings -H "Content-Type: application/json" -H "Idempotency-Key: demo-key-1" -d "{\"seller_id\":\"s-1005\",\"title\":\"iPhone 14 Pro\",\"description\":\"Good condition, original box\",\"price_vnd\":6000000,\"category_id\":\"c-phones\"}"
```

The listing-id for the above command is:
lst-a025e0793ed14c129bc30db41e3df0f1

```bash
# Poll for moderation outcome
curl -s http://localhost:8080/v1/listings/lst-a025e0793ed14c129bc30db41e3df0f1

# Apply a human moderator decision (when status is needs_human)
curl -s -X POST http://localhost:8080/v1/listings/lst-a025e0793ed14c129bc30db41e3df0f1/decision -H "Content-Type: application/json" -d "{\"decision\":\"approve\",\"moderator_id\":\"mod-1\",\"note\":\"Verified seller identity\"}"
```

## Project Layout

```
├── AGENTS.md            # AI agent configuration & project constraints
├── ARCHITECTURE.md      # System design, concurrency, probes, production next steps
├── ASSUMPTIONS.md       # Explicit resolutions for brief ambiguities/contradictions
├── AI-NOTES.md          # Account of AI-assisted development
├── GEMINI.md            # AI agent system prompt and rules
├── Makefile             # run / test contract
├── Dockerfile
├── compose.yaml         # Runtime stack (PostgreSQL 16 + API)
├── compose.test.yaml    # Isolated test stack
├── openapi.yaml         # Normative HTTP contract
├── seed/                # Startup seed data (sellers, categories, banned keywords)
├── src/moderation/
│   ├── domain/          # Pure models, hashing, and R1–R5 rule engine
│   ├── ports/           # Storage, job queue, and seed catalog interfaces
│   ├── adapters/        # PostgreSQL store/queue and JSON seed loader
│   ├── application/     # ListingService and ModerationWorker
│   └── api/             # FastAPI routes, schemas, and OpenAPI error handlers
└── tests/
    ├── unit/            # Fast pure unit & TestClient contract tests
    └── integration/     # PostgreSQL end-to-end & concurrency race tests
```

## Agent Configuration

Project-specific AI agent instructions live in [`AGENTS.md`](./AGENTS.md) at the repository root.
