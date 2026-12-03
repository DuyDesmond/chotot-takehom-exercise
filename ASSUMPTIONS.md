# Assumptions & Design Decisions

Every ambiguity, omission, or contradiction identified across the brief, `openapi.yaml`, and `seed/` fixtures is recorded below.

---

## A1 — R1 ("always rejected") vs R4 ("bypasses moderation entirely")

**Ambiguity:** R1 states that a listing matching a banned keyword is *"always rejected"*. R4 states that a seller with `trust_score >= 80` *"bypasses moderation entirely — their listings are published immediately."* Both cannot hold simultaneously when a trusted seller (e.g., `s-1001`, trust 92) submits a listing containing `"replica"` or `"stolen"`.
**Decision:** **R1 overrides R4.** Banned keywords are always evaluated and always produce `auto_rejected`, regardless of `trust_score`.
**Rationale:** Trust & safety / legal compliance (counterfeit or stolen goods) cannot be bypassed by historical reputation—especially because high-trust accounts are prime targets for account takeover. To decide differently, we would need an explicit product requirement that trusted sellers are legally vetted and immune to keyword filters.
**Cost of being wrong:** If trusted sellers were expected to publish listings containing banned terms (e.g., an authorized reseller writing `"not a replica"`), those listings will be auto-rejected instead of published.

---

## A2 — R4 (`trust_score >= 80`) vs R5 (`verified: false`)

**Ambiguity:** `seed/sellers.json` includes seller `s-1005` (`trust_score: 88, verified: false, note: "unverified, high trust"`). R4 says `trust_score >= 80` bypasses moderation and publishes immediately; R5 says `verified: false` goes to `needs_human`.
**Decision:** **R5 overrides R4.** Only *verified* sellers with `trust_score >= 80` qualify for the R4 bypass. Unverified high-trust sellers (`s-1005`) escalate to `needs_human`.
**Rationale:** Verification is an identity/KYC gate; bypassing human review for an unverified account defeats the purpose of R5. To decide differently, we would need to know that `trust_score` already subsumes verification in the upstream identity system.
**Cost of being wrong:** Listings from unverified high-trust sellers incur human moderation latency instead of publishing automatically.

---

## A3 — R4 ("published immediately") vs async `POST /v1/listings`

**Ambiguity:** `POST /v1/listings` must return `202 Accepted` with status `pending` and *"does not evaluate the listing inline."* R4 says trusted sellers' listings *"are published immediately."*
**Decision:** `POST /v1/listings` always returns `202 Accepted` with status `pending` and enqueues the job; the background worker fast-tracks qualifying R4 listings directly to `published` (skipping R2 and R3).
**Rationale:** Preserves the normative wire contract in `openapi.yaml` and keeps the HTTP write path decoupled from rule evaluation. To decide differently, `openapi.yaml` would need to allow synchronous `200`/`201` with `published` on `POST /v1/listings`.
**Cost of being wrong:** Clients polling `GET /v1/listings/{id}` see a brief `pending` window (typically <100ms) before `published`, which is already the expected client polling flow.

---

## A4 — Idempotency key mechanism, optionality, and conflict definition

**Ambiguity:** The brief requires that two `POST /v1/listings` requests *"with the same key must produce exactly one listing,"* and `openapi.yaml` defines `200` (replay) and `409` (key reused with different request body), but `openapi.yaml` does not specify the header or field name, whether the key is required, or how body equality is computed.
**Decision:** Accept an optional `Idempotency-Key` HTTP header (standard IETF draft convention). When omitted or blank, every request creates a new listing (`202`). When present, uniqueness is enforced via a `UNIQUE` constraint on `listings.idempotency_key`, and body equality is checked using a SHA-256 hash of the canonicalized `ListingRequest` fields (`seller_id`, `title`, `description`, `price_vnd`, `category_id`). Matching hash returns `200` with the existing listing's current `id` and `status`; mismatched hash returns `409`.
**Rationale:** Making the header optional ensures clients that do not send it (including simple smoke tests) still work, while clients that do send it get strict race-free idempotency. Canonical field hashing ignores harmless JSON key-order or whitespace differences.
**Cost of being wrong:** If a client sends the key under a different header name (e.g. `X-Idempotency-Key`) or body field, deduplication will not trigger. Adding an alias fallback is a trivial one-line change if needed.

---

## A5 — Lifecycle gaps (`draft`, `auto_approved` → `published`, `expired`)

**Ambiguity:** The lifecycle diagram shows `draft -> pending -> auto_approved -> published -> expired`, but `openapi.yaml` omits `draft` from the `Status` enum and defines no trigger or TTL for `auto_approved -> published` or `published -> expired`.
**Decision:**
- `draft` is not exposed; all submitted listings enter at `pending`.
- Listings approved by automated moderation (either via R4 bypass or passing all rules) transition directly to `published` in the worker commit (representing immediate publication after auto-approval).
- `expired` is retained in the `Status` enum for contract compatibility, but no background expiry TTL job is implemented because no expiry duration is specified.
**Rationale:** Matches `openapi.yaml` strictly and avoids inventing an arbitrary expiry TTL (YAGNI). Immediate publication avoids leaving approved listings stranded in `auto_approved` with no consumer to publish them.
**Cost of being wrong:** A conformance test asserting `status == "auto_approved"` as a terminal state would instead observe `"published"`. If a separate publication step is required, the worker can commit `auto_approved` and a separate publisher can transition `auto_approved -> published`.

---

## A6 — R3 duplicate definition ("active", "the same", and concurrent identical submissions)

**Ambiguity:** R3 states: *"If the same seller already has another active listing that is the same as this one, the new listing is rejected as a duplicate."* Neither "active" nor "the same" is defined.
**Decision:**
- **Active statuses:** `pending`, `auto_approved`, `needs_human`, and `published` (excludes `auto_rejected`, `rejected`, and `expired`).
- **Sameness:** Same `seller_id`, same `category_id`, and identical normalized `title` + normalized `description` (trimmed, lowercased, collapsed whitespace). Price differences alone do not bypass duplicate detection.
- **Deterministic tie-breaking:** Only listings strictly earlier by `(created_at, id)` count as the existing original.
**Rationale:** Including `pending` and `needs_human` prevents a seller from flooding duplicates before moderation finishes. Deterministic `(created_at, id)` ordering ensures that two concurrent identical submissions (with different idempotency keys) do not mutually reject each other—the earlier one proceeds and the later one is rejected.
**Cost of being wrong:** If a seller legitimately relists the exact same item at a different price while the old one is still active, it will be rejected as a duplicate; conversely, slightly reworded spam will not be caught without fuzzy/embedding similarity.

---

## A7 — R2 price anomaly boundaries and `price_vnd = 0`

**Ambiguity:** R2 triggers when price is *"more than 3x or less than one-third of the median price."* Boundary inclusivity, floating-point rounding, and `price_vnd = 0` (allowed by `openapi.yaml` `minimum: 0`) are not specified.
**Decision:** Strictly exclusive bounds using exact integer arithmetic: `price_vnd > median * 3` or `price_vnd * 3 < median`. Exact `3 * median` and `median / 3` pass; `price_vnd = 0` satisfies `0 * 3 < median` and escalates to `needs_human`.
**Rationale:** Integer arithmetic eliminates float rounding edge cases (e.g. `median = 450_000` vs non-divisible medians). Escalating `0 VND` listings to human review is safer than auto-publishing potential bait/scam listings.
**Cost of being wrong:** Free-giveaway listings (`price_vnd = 0`) require human approval instead of auto-publishing.

---

## A8 — Multi-rule evaluation and outcome precedence

**Ambiguity:** The brief does not state whether rule evaluation short-circuits on the first match or collects all matching rules, nor how conflicting outcomes (e.g., R2 escalate + R3 reject) resolve.
**Decision:** Unless R4 bypasses R2 and R3, all applicable rules are evaluated and every fired rule is returned in `decision.reasons`. Final outcome precedence is `rejected` (R1, R3) > `escalated` (R2, R5) > `approved` (R4 or `AUTO_APPROVE`).
**Rationale:** Reporting all triggered rules gives human moderators full context without inspecting code (explainability requirement). Rejections strictly dominate escalations so prohibited or duplicate listings never waste moderator queue capacity.
**Cost of being wrong:** Slightly more work per listing (still microseconds locally); negligible downside.

---

## A9 — R1 word-boundary matching for multi-word and Vietnamese terms

**Ambiguity:** `seed/banned_keywords.json` contains multi-word unaccented Vietnamese phrases (`"hang gia"`, `"hang nhai"`). The brief does not specify how whitespace or Vietnamese diacritics (`"hàng giả"`) should be handled.
**Decision:** Compile each seed keyword as `\b...\b` with `\s+` between tokens, case-insensitive, and match against both raw text and Unicode-diacritic-folded text (including `đ -> d`). Always embed the exact seed keyword verbatim in `Reason.message` (per `openapi.yaml`).
**Rationale:** Prevents trivial evasion via extra spaces or Vietnamese accents while preserving strict word boundaries (so `"faked"` does not falsely match `"fake"`) and honoring `openapi.yaml`'s verbatim keyword rule.
**Cost of being wrong:** Rare false positive if an accented Vietnamese phrase folds onto a banned unaccented term with a different meaning.

---

## A10 — Human decision `Reason` representation and replacing automated `Decision`

**Ambiguity:** `openapi.yaml` requires `Decision.reasons` to contain `{rule_id, message}` even after a human moderator decides, and notes that *"a human resolution may replace the automated escalation outcome."* No `rule_id` convention for human decisions is specified.
**Decision:** Human resolution replaces `listing.decision` with `outcome = "approved"` (`published`) or `"rejected"` (`rejected`) and a single reason using `rule_id = "HUMAN_APPROVE"` or `"HUMAN_REJECT"`, including `moderator_id` and optional `note` in both `message` and `detail`.
**Rationale:** Keeps `GET /v1/listings/{id}` strictly compliant with `openapi.yaml` without requiring a new history endpoint.
**Cost of being wrong:** Prior automated escalation reasons are overwritten on the listing record. In production, we would persist an append-only `moderation_events` audit table alongside the current `decision` snapshot.
