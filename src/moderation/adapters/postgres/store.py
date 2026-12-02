from __future__ import annotations

from typing import Any
import uuid

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from moderation.adapters.postgres.schema import SCHEMA_STATEMENTS
from moderation.domain.models import (
    ACTIVE_LISTING_STATUSES,
    Decision,
    Listing,
    ListingDraft,
    ListingStatus,
)
from moderation.ports.interfaces import (
    CreateListingResult,
    HumanDecisionCommitResult,
    JobQueue,
    ListingStore,
    ModerationJob,
)

_ACTIVE_STATUS_VALUES: list[str] = [s.value for s in ACTIVE_LISTING_STATUSES]

_LISTING_COLUMNS = """
    id, seller_id, title, description, price_vnd, category_id,
    status, created_at, decided_at, decision
"""


def _row_to_listing(row: dict[str, Any]) -> Listing:
    raw_decision = row["decision"]
    decision = Decision.from_dict(raw_decision) if raw_decision is not None else None
    return Listing(
        id=str(row["id"]),
        seller_id=str(row["seller_id"]),
        title=str(row["title"]),
        description=str(row["description"]),
        price_vnd=int(row["price_vnd"]),
        category_id=str(row["category_id"]),
        status=ListingStatus(row["status"]),
        created_at=row["created_at"],
        decided_at=row["decided_at"],
        decision=decision,
    )


class PostgresStore(ListingStore, JobQueue):
    """PostgreSQL-backed listing repository and SKIP LOCKED moderation job queue."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 2,
        max_size: int = 16,
        max_job_attempts: int = 5,
    ) -> None:
        self._max_job_attempts = max_job_attempts
        self._pool = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={"row_factory": dict_row},
        )

    def open(self) -> None:
        self._pool.open(wait=True, timeout=30.0)

    def close(self) -> None:
        self._pool.close()

    def ensure_schema(self) -> None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                for stmt in SCHEMA_STATEMENTS:
                    cur.execute(stmt)
            conn.commit()

    def ping(self) -> bool:
        try:
            with self._pool.connection(timeout=2.0) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            return True
        except Exception:
            return False

    def create_listing(
        self,
        draft: ListingDraft,
        *,
        request_hash: str,
        duplicate_fingerprint: str,
        idempotency_key: str | None,
    ) -> CreateListingResult:
        # Retry once if a concurrent conflicting transaction rolled back between
        # ON CONFLICT DO NOTHING and the follow-up SELECT.
        for _ in range(2):
            listing_id = f"lst-{uuid.uuid4().hex}"
            with self._pool.connection() as conn:
                with conn.cursor() as cur:
                    if idempotency_key is None:
                        cur.execute(
                            f"""
                            INSERT INTO listings (
                                id, seller_id, title, description, price_vnd,
                                category_id, status, idempotency_key,
                                request_hash, duplicate_fingerprint
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, %s, %s)
                            RETURNING {_LISTING_COLUMNS}
                            """,
                            (
                                listing_id,
                                draft.seller_id,
                                draft.title,
                                draft.description,
                                draft.price_vnd,
                                draft.category_id,
                                ListingStatus.PENDING.value,
                                request_hash,
                                duplicate_fingerprint,
                            ),
                        )
                        row = cur.fetchone()
                        assert row is not None
                        cur.execute(
                            """
                            INSERT INTO moderation_jobs (listing_id, max_attempts)
                            VALUES (%s, %s)
                            """,
                            (listing_id, self._max_job_attempts),
                        )
                        conn.commit()
                        return CreateListingResult(listing=_row_to_listing(row), created=True)

                    cur.execute(
                        f"""
                        INSERT INTO listings (
                            id, seller_id, title, description, price_vnd,
                            category_id, status, idempotency_key,
                            request_hash, duplicate_fingerprint
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        RETURNING {_LISTING_COLUMNS}
                        """,
                        (
                            listing_id,
                            draft.seller_id,
                            draft.title,
                            draft.description,
                            draft.price_vnd,
                            draft.category_id,
                            ListingStatus.PENDING.value,
                            idempotency_key,
                            request_hash,
                            duplicate_fingerprint,
                        ),
                    )
                    inserted = cur.fetchone()
                    if inserted is not None:
                        cur.execute(
                            """
                            INSERT INTO moderation_jobs (listing_id, max_attempts)
                            VALUES (%s, %s)
                            """,
                            (listing_id, self._max_job_attempts),
                        )
                        conn.commit()
                        return CreateListingResult(listing=_row_to_listing(inserted), created=True)

                    cur.execute(
                        f"""
                        SELECT {_LISTING_COLUMNS}, request_hash
                        FROM listings
                        WHERE idempotency_key = %s
                        """,
                        (idempotency_key,),
                    )
                    existing = cur.fetchone()
                    conn.commit()

                    if existing is None:
                        continue

                    conflict = str(existing["request_hash"]) != request_hash
                    return CreateListingResult(
                        listing=_row_to_listing(existing),
                        created=False,
                        conflict=conflict,
                    )

        raise RuntimeError("Failed to resolve idempotent listing creation after retry")

    def get_listing(self, listing_id: str) -> Listing | None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {_LISTING_COLUMNS} FROM listings WHERE id = %s",
                    (listing_id,),
                )
                row = cur.fetchone()
        return _row_to_listing(row) if row is not None else None

    def list_listings(
        self,
        *,
        seller_id: str | None = None,
        status: ListingStatus | None = None,
        limit: int = 20,
    ) -> list[Listing]:
        clauses: list[str] = []
        params: list[Any] = []
        if seller_id is not None:
            clauses.append("seller_id = %s")
            params.append(seller_id)
        if status is not None:
            clauses.append("status = %s")
            params.append(status.value)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT {_LISTING_COLUMNS}
                    FROM listings
                    {where_sql}
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s
                    """,
                    params,
                )
                rows = cur.fetchall()
        return [_row_to_listing(row) for row in rows]

    def find_earlier_active_duplicate(
        self,
        listing: Listing,
        duplicate_fingerprint: str,
    ) -> str | None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id
                    FROM listings
                    WHERE seller_id = %s
                      AND duplicate_fingerprint = %s
                      AND status = ANY(%s)
                      AND id <> %s
                      AND (created_at, id) < (%s, %s)
                    ORDER BY created_at ASC, id ASC
                    LIMIT 1
                    """,
                    (
                        listing.seller_id,
                        duplicate_fingerprint,
                        _ACTIVE_STATUS_VALUES,
                        listing.id,
                        listing.created_at,
                        listing.id,
                    ),
                )
                row = cur.fetchone()
        return str(row["id"]) if row is not None else None

    def commit_automated_decision(
        self,
        listing_id: str,
        target_status: ListingStatus,
        decision: Decision,
        job_id: int,
    ) -> bool:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE listings
                    SET status = %s,
                        decided_at = NOW(),
                        decision = %s
                    WHERE id = %s
                      AND status = %s
                    """,
                    (
                        target_status.value,
                        Jsonb(decision.to_dict()),
                        listing_id,
                        ListingStatus.PENDING.value,
                    ),
                )
                committed = cur.rowcount == 1
                cur.execute(
                    """
                    UPDATE moderation_jobs
                    SET status = 'completed',
                        locked_until = NULL,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (job_id,),
                )
            conn.commit()
        return committed

    def commit_human_decision(
        self,
        listing_id: str,
        target_status: ListingStatus,
        decision: Decision,
    ) -> HumanDecisionCommitResult:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    UPDATE listings
                    SET status = %s,
                        decided_at = NOW(),
                        decision = %s
                    WHERE id = %s
                      AND status = %s
                    RETURNING {_LISTING_COLUMNS}
                    """,
                    (
                        target_status.value,
                        Jsonb(decision.to_dict()),
                        listing_id,
                        ListingStatus.NEEDS_HUMAN.value,
                    ),
                )
                updated = cur.fetchone()
                if updated is not None:
                    conn.commit()
                    return HumanDecisionCommitResult(listing=_row_to_listing(updated))

                cur.execute("SELECT 1 FROM listings WHERE id = %s", (listing_id,))
                exists = cur.fetchone() is not None
            conn.commit()

        if not exists:
            return HumanDecisionCommitResult(listing=None, not_found=True)
        return HumanDecisionCommitResult(listing=None, conflict=True)

    def claim_next_job(self, lease_seconds: int) -> ModerationJob | None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    WITH candidate AS (
                        SELECT id
                        FROM moderation_jobs
                        WHERE (status = 'queued' AND run_after <= NOW())
                           OR (status = 'processing' AND locked_until < NOW())
                        ORDER BY created_at ASC, id ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    UPDATE moderation_jobs j
                    SET status = 'processing',
                        attempts = j.attempts + 1,
                        locked_until = NOW() + (%s * INTERVAL '1 second'),
                        updated_at = NOW()
                    FROM candidate
                    WHERE j.id = candidate.id
                    RETURNING j.id, j.listing_id, j.attempts, j.max_attempts
                    """,
                    (lease_seconds,),
                )
                row = cur.fetchone()
            conn.commit()

        if row is None:
            return None
        return ModerationJob(
            id=int(row["id"]),
            listing_id=str(row["listing_id"]),
            attempts=int(row["attempts"]),
            max_attempts=int(row["max_attempts"]),
        )

    def schedule_retry(self, job_id: int, delay_seconds: float, error_message: str) -> None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE moderation_jobs
                    SET status = 'queued',
                        run_after = NOW() + (%s * INTERVAL '1 second'),
                        locked_until = NULL,
                        last_error = %s,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (delay_seconds, error_message[:1000], job_id),
                )
            conn.commit()

    def mark_failed(self, job_id: int, error_message: str) -> None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE moderation_jobs
                    SET status = 'failed',
                        locked_until = NULL,
                        last_error = %s,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (error_message[:1000], job_id),
                )
            conn.commit()

    def mark_completed(self, job_id: int) -> None:
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE moderation_jobs
                    SET status = 'completed',
                        locked_until = NULL,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (job_id,),
                )
            conn.commit()
