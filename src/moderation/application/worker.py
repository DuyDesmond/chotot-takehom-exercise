from __future__ import annotations

import logging
import threading

from moderation.domain.hashing import compute_duplicate_fingerprint
from moderation.domain.models import EvaluationContext, ListingStatus
from moderation.domain.rules import RuleEngine
from moderation.ports.interfaces import JobQueue, ListingStore, SeedCatalog

logger = logging.getLogger(__name__)


class ModerationWorker:
    """Background worker pool that claims and evaluates pending listings."""

    def __init__(
        self,
        store: ListingStore,
        queue: JobQueue,
        catalog: SeedCatalog,
        rule_engine: RuleEngine,
        *,
        concurrency: int = 2,
        poll_interval_seconds: float = 0.05,
        lease_seconds: int = 30,
        base_retry_delay_seconds: float = 0.5,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self._store = store
        self._queue = queue
        self._catalog = catalog
        self._rule_engine = rule_engine
        self._concurrency = concurrency
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._base_retry_delay_seconds = base_retry_delay_seconds

        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if self._threads:
            return
        self._stop_event.clear()
        for idx in range(self._concurrency):
            thread = threading.Thread(
                target=self._run_loop,
                name=f"moderation-worker-{idx + 1}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        for thread in self._threads:
            thread.join(timeout=timeout)
        self._threads.clear()

    def is_healthy(self) -> bool:
        return (
            not self._stop_event.is_set()
            and len(self._threads) == self._concurrency
            and all(thread.is_alive() for thread in self._threads)
        )

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                worked = self.process_one()
            except Exception:
                logger.exception("Unexpected error in moderation worker loop")
                worked = False

            if not worked:
                self._stop_event.wait(self._poll_interval_seconds)

    def process_one(self) -> bool:
        """Claim and process a single job. Returns True if a job was claimed."""
        job = self._queue.claim_next_job(self._lease_seconds)
        if job is None:
            return False

        if job.attempts > job.max_attempts:
            logger.error(
                "Job %s for listing %s exceeded max attempts (%s); marking failed",
                job.id,
                job.listing_id,
                job.max_attempts,
            )
            self._queue.mark_failed(job.id, "max attempts exceeded after lease expiry")
            return True

        try:
            listing = self._store.get_listing(job.listing_id)
            if listing is None or listing.status != ListingStatus.PENDING:
                self._queue.mark_completed(job.id)
                return True

            seller = self._catalog.get_seller(listing.seller_id)
            category = self._catalog.get_category(listing.category_id)
            if seller is None or category is None:
                self._queue.mark_failed(
                    job.id,
                    f"missing seed reference (seller={listing.seller_id}, category={listing.category_id})",
                )
                return True

            fingerprint = compute_duplicate_fingerprint(
                listing.category_id,
                listing.title,
                listing.description,
            )
            duplicate_id = self._store.find_earlier_active_duplicate(listing, fingerprint)
            result = self._rule_engine.evaluate(
                EvaluationContext(
                    listing=listing,
                    seller=seller,
                    category=category,
                    duplicate_listing_id=duplicate_id,
                )
            )
            committed = self._store.commit_automated_decision(
                listing.id,
                result.target_status,
                result.decision,
                job.id,
            )
            if not committed:
                logger.info(
                    "Skipped stale automated commit for listing %s (job %s)",
                    listing.id,
                    job.id,
                )
        except Exception as exc:
            logger.exception("Error evaluating listing %s (job %s)", job.listing_id, job.id)
            if job.attempts >= job.max_attempts:
                self._queue.mark_failed(job.id, str(exc))
            else:
                delay = self._base_retry_delay_seconds * (2 ** (job.attempts - 1))
                self._queue.schedule_retry(job.id, delay, str(exc))

        return True
