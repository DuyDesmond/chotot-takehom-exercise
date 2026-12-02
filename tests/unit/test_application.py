from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from moderation.adapters.seed.loader import JsonSeedCatalog
from moderation.application.errors import (
    IdempotencyConflictError,
    InvalidStateTransitionError,
    ListingNotFoundError,
    UnknownReferenceError,
)
from moderation.application.service import ListingService
from moderation.application.worker import ModerationWorker
from moderation.domain.models import (
    ACTIVE_LISTING_STATUSES,
    Decision,
    DecisionOutcome,
    HumanDecisionAction,
    Listing,
    ListingDraft,
    ListingStatus,
)
from moderation.domain.rules import RuleEngine
from moderation.ports.interfaces import (
    CreateListingResult,
    HumanDecisionCommitResult,
    JobQueue,
    ListingStore,
    ModerationJob,
)

SEED_DIR = Path(__file__).resolve().parents[2] / "seed"


class InMemoryStoreAndQueue(ListingStore, JobQueue):
    def __init__(self, *, max_attempts: int = 3) -> None:
        self.listings: dict[str, Listing] = {}
        self.request_hashes: dict[str, str] = {}
        self.fingerprints: dict[str, str] = {}
        self.idempotency_index: dict[str, str] = {}
        self.jobs: list[dict[str, object]] = []
        self._seq = 0
        self._max_attempts = max_attempts
        self.fail_on_find_duplicate = False

    def create_listing(
        self,
        draft: ListingDraft,
        *,
        request_hash: str,
        duplicate_fingerprint: str,
        idempotency_key: str | None,
    ) -> CreateListingResult:
        if idempotency_key is not None and idempotency_key in self.idempotency_index:
            existing_id = self.idempotency_index[idempotency_key]
            existing = self.listings[existing_id]
            conflict = self.request_hashes[existing_id] != request_hash
            return CreateListingResult(listing=existing, created=False, conflict=conflict)

        self._seq += 1
        listing_id = f"lst-{self._seq}"
        listing = Listing(
            id=listing_id,
            seller_id=draft.seller_id,
            title=draft.title,
            description=draft.description,
            price_vnd=draft.price_vnd,
            category_id=draft.category_id,
            status=ListingStatus.PENDING,
            created_at=datetime(2026, 1, 1, 0, 0, self._seq, tzinfo=timezone.utc),
        )
        self.listings[listing_id] = listing
        self.request_hashes[listing_id] = request_hash
        self.fingerprints[listing_id] = duplicate_fingerprint
        if idempotency_key is not None:
            self.idempotency_index[idempotency_key] = listing_id
        self.jobs.append(
            {
                "id": len(self.jobs) + 1,
                "listing_id": listing_id,
                "status": "queued",
                "attempts": 0,
                "max_attempts": self._max_attempts,
                "last_error": None,
                "delay": 0.0,
            }
        )
        return CreateListingResult(listing=listing, created=True)

    def get_listing(self, listing_id: str) -> Listing | None:
        return self.listings.get(listing_id)

    def list_listings(
        self,
        *,
        seller_id: str | None = None,
        status: ListingStatus | None = None,
        limit: int = 20,
    ) -> list[Listing]:
        items = list(self.listings.values())
        if seller_id is not None:
            items = [i for i in items if i.seller_id == seller_id]
        if status is not None:
            items = [i for i in items if i.status == status]
        items.sort(key=lambda i: (i.created_at, i.id), reverse=True)
        return items[:limit]

    def find_earlier_active_duplicate(
        self,
        listing: Listing,
        duplicate_fingerprint: str,
    ) -> str | None:
        if self.fail_on_find_duplicate:
            raise RuntimeError("transient db error")
        candidates = [
            other
            for other in self.listings.values()
            if other.id != listing.id
            and other.seller_id == listing.seller_id
            and other.status in ACTIVE_LISTING_STATUSES
            and self.fingerprints[other.id] == duplicate_fingerprint
            and (other.created_at, other.id) < (listing.created_at, listing.id)
        ]
        candidates.sort(key=lambda i: (i.created_at, i.id))
        return candidates[0].id if candidates else None

    def commit_automated_decision(
        self,
        listing_id: str,
        target_status: ListingStatus,
        decision: Decision,
        job_id: int,
    ) -> bool:
        self.mark_completed(job_id)
        listing = self.listings.get(listing_id)
        if listing is None or listing.status != ListingStatus.PENDING:
            return False
        self.listings[listing_id] = replace(
            listing,
            status=target_status,
            decided_at=datetime.now(timezone.utc),
            decision=decision,
        )
        return True

    def commit_human_decision(
        self,
        listing_id: str,
        target_status: ListingStatus,
        decision: Decision,
    ) -> HumanDecisionCommitResult:
        listing = self.listings.get(listing_id)
        if listing is None:
            return HumanDecisionCommitResult(listing=None, not_found=True)
        if listing.status != ListingStatus.NEEDS_HUMAN:
            return HumanDecisionCommitResult(listing=None, conflict=True)
        updated = replace(
            listing,
            status=target_status,
            decided_at=datetime.now(timezone.utc),
            decision=decision,
        )
        self.listings[listing_id] = updated
        return HumanDecisionCommitResult(listing=updated)

    def ping(self) -> bool:
        return True

    def claim_next_job(self, lease_seconds: int) -> ModerationJob | None:
        for job in self.jobs:
            if job["status"] == "queued":
                job["status"] = "processing"
                job["attempts"] = int(job["attempts"]) + 1
                return ModerationJob(
                    id=int(job["id"]),
                    listing_id=str(job["listing_id"]),
                    attempts=int(job["attempts"]),
                    max_attempts=int(job["max_attempts"]),
                )
        return None

    def schedule_retry(self, job_id: int, delay_seconds: float, error_message: str) -> None:
        job = self.jobs[job_id - 1]
        job["status"] = "queued"
        job["delay"] = delay_seconds
        job["last_error"] = error_message

    def mark_failed(self, job_id: int, error_message: str) -> None:
        job = self.jobs[job_id - 1]
        job["status"] = "failed"
        job["last_error"] = error_message

    def mark_completed(self, job_id: int) -> None:
        job = self.jobs[job_id - 1]
        job["status"] = "completed"


def _setup() -> tuple[InMemoryStoreAndQueue, ListingService, ModerationWorker]:
    catalog = JsonSeedCatalog(SEED_DIR)
    store = InMemoryStoreAndQueue()
    service = ListingService(store, catalog)
    worker = ModerationWorker(
        store,
        store,
        catalog,
        RuleEngine(catalog.banned_keywords()),
        concurrency=1,
        base_retry_delay_seconds=0.5,
    )
    return store, service, worker


def test_submit_rejects_unknown_seller_and_category() -> None:
    _, service, _ = _setup()

    with pytest.raises(UnknownReferenceError):
        service.submit_listing(
            ListingDraft("s-nope", "Phone", "Desc", 5_000_000, "c-phones")
        )

    with pytest.raises(UnknownReferenceError):
        service.submit_listing(
            ListingDraft("s-1002", "Phone", "Desc", 5_000_000, "c-nope")
        )


def test_submit_idempotency_replay_and_conflict() -> None:
    _, service, _ = _setup()
    draft = ListingDraft("s-1002", "Phone", "Clean", 6_000_000, "c-phones")

    first = service.submit_listing(draft, idempotency_key="key-1")
    replay = service.submit_listing(draft, idempotency_key="key-1")

    assert first.created is True
    assert replay.created is False
    assert replay.listing.id == first.listing.id

    different = ListingDraft("s-1002", "Phone", "Clean", 7_000_000, "c-phones")
    with pytest.raises(IdempotencyConflictError):
        service.submit_listing(different, idempotency_key="key-1")


def test_worker_escalates_unverified_and_human_resolves_once() -> None:
    _, service, worker = _setup()
    submitted = service.submit_listing(
        ListingDraft("s-1005", "iPhone 14", "Mint", 6_000_000, "c-phones")
    )
    assert submitted.listing.status == ListingStatus.PENDING

    assert worker.process_one() is True
    escalated = service.get_listing(submitted.listing.id)
    assert escalated.status == ListingStatus.NEEDS_HUMAN
    assert escalated.decision is not None
    assert escalated.decision.outcome == DecisionOutcome.ESCALATED

    resolved = service.apply_human_decision(
        submitted.listing.id,
        action=HumanDecisionAction.APPROVE,
        moderator_id="mod-1",
        note="Verified via call",
    )
    assert resolved.status == ListingStatus.PUBLISHED
    assert resolved.decision is not None
    assert resolved.decision.outcome == DecisionOutcome.APPROVED
    assert resolved.decision.reasons[0].rule_id == "HUMAN_APPROVE"

    with pytest.raises(InvalidStateTransitionError):
        service.apply_human_decision(
            submitted.listing.id,
            action=HumanDecisionAction.REJECT,
            moderator_id="mod-2",
        )

    with pytest.raises(ListingNotFoundError):
        service.apply_human_decision(
            "lst-missing",
            action=HumanDecisionAction.APPROVE,
            moderator_id="mod-1",
        )


def test_worker_retries_with_backoff_then_marks_failed() -> None:
    store, service, worker = _setup()
    store.fail_on_find_duplicate = True
    service.submit_listing(
        ListingDraft("s-1002", "iPhone 14", "Mint", 6_000_000, "c-phones")
    )

    assert worker.process_one() is True
    assert store.jobs[0]["status"] == "queued"
    assert store.jobs[0]["delay"] == 0.5

    assert worker.process_one() is True
    assert store.jobs[0]["status"] == "queued"
    assert store.jobs[0]["delay"] == 1.0

    assert worker.process_one() is True
    assert store.jobs[0]["status"] == "failed"
