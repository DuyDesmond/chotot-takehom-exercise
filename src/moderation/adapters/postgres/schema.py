from __future__ import annotations

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS listings (
        id TEXT PRIMARY KEY,
        seller_id TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        price_vnd BIGINT NOT NULL CHECK (price_vnd >= 0),
        category_id TEXT NOT NULL,
        status TEXT NOT NULL,
        idempotency_key TEXT UNIQUE,
        request_hash TEXT NOT NULL,
        duplicate_fingerprint TEXT NOT NULL,
        decision JSONB,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        decided_at TIMESTAMPTZ
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_listings_created_at_id
        ON listings (created_at DESC, id DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_listings_seller_status
        ON listings (seller_id, status, created_at DESC, id DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_listings_active_duplicates
        ON listings (seller_id, duplicate_fingerprint, created_at ASC, id ASC)
        WHERE status IN ('pending', 'auto_approved', 'needs_human', 'published')
    """,
    """
    CREATE TABLE IF NOT EXISTS moderation_jobs (
        id BIGSERIAL PRIMARY KEY,
        listing_id TEXT NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'queued',
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 5,
        run_after TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        locked_until TIMESTAMPTZ,
        last_error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_moderation_jobs_claimable
        ON moderation_jobs (run_after ASC, created_at ASC, id ASC)
        WHERE status IN ('queued', 'processing')
    """,
)
