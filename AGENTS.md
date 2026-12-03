# Agent Configuration — Listing Moderation Service

Project-specific constraints and conventions for AI assistants working on this repository.

## Normative Contracts

- `openapi.yaml` is the wire contract. Never alter defined paths, status codes, or response shapes.
- **Critical FastAPI gotcha:** FastAPI returns `422` for Pydantic validation errors by default, but `openapi.yaml` requires:
  - `400` (`Error` schema: `{"error": {"code": ..., "message": ...}}`) for malformed/invalid request bodies.
  - `422` **only** when `seller_id` or `category_id` does not exist in `seed/`.
    Always keep the custom `RequestValidationError` handler mapped to `400`.
- **R1 explainability contract:** When `rule_id == "R1"`, `Reason.message` MUST contain the matched term from `seed/banned_keywords.json` verbatim (ignoring case). Putting the term only in `detail` fails conformance.

## Architecture & Design Rules

- Keep `src/moderation/domain/` pure Python with zero I/O (no DB, no HTTP, no filesystem).
- Keep `seed/` untouched; load it at startup using `pathlib`.
- Follow SRP and dependency inversion: `application/` depends on `ports/` ABCs, not `adapters/postgres/`.
- **No dual-write:** Listing creation and `moderation_jobs` enqueue MUST occur in the same PostgreSQL transaction.
- **At-most-one committed result per phase:**
  - Automated moderation commits only via `WHERE id = %s AND status = 'pending'`.
  - Human resolution commits only via `WHERE id = %s AND status = 'needs_human'`.
  - Never perform a read-then-unconditional-write on listing status.

## Rule Precedence (see `ASSUMPTIONS.md`)

- **R1** (banned keywords) always evaluates and overrides **R4** (trusted sellers).
- **R5** (`verified: false`) overrides **R4** (`trust_score >= 80`), e.g. seller `s-1005` escalates to `needs_human`.
- **R4** (`trust_score >= 80` and `verified: true` and no R1 hit) bypasses **R2** and **R3**.
- **R2** uses exact integer arithmetic (`price_vnd > median * 3` or `price_vnd * 3 < median`) to avoid float rounding issues.
- Outcome precedence when multiple rules fire: `rejected` > `escalated` > `approved`.

## Operational Constraints

- Clean-machine contract: only `make`, `docker`, and `curl` are guaranteed on the host.
- `make run` must honor `PORT` (default `8080`), answer within 180s on a cold Docker cache, stay in the foreground, and clean up containers on exit.
- `make test` must be self-contained (isolated compose project, no conflict with `make run`), clean up its own containers/volumes, and exit nonzero on failure.
- Never commit `BRIEF.md`.
