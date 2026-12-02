from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from moderation.domain.models import (
    Category,
    Decision,
    Listing,
    ListingDraft,
    ListingStatus,
    Seller,
)


@dataclass(frozen=True)
class CreateListingResult:
    listing: Listing
    created: bool
    conflict: bool = False


@dataclass(frozen=True)
class HumanDecisionCommitResult:
    listing: Listing | None
    not_found: bool = False
    conflict: bool = False


@dataclass(frozen=True)
class ModerationJob:
    id: int
    listing_id: str
    attempts: int
    max_attempts: int


class SeedCatalog(ABC):
    """Read-only catalog of sellers, categories, and banned keywords loaded at startup."""

    @abstractmethod
    def get_seller(self, seller_id: str) -> Seller | None:
        pass

    @abstractmethod
    def get_category(self, category_id: str) -> Category | None:
        pass

    @abstractmethod
    def banned_keywords(self) -> tuple[str, ...]:
        pass


class ListingStore(ABC):
    """Transactional persistence contract for listings and atomic phase commits."""

    @abstractmethod
    def create_listing(
        self,
        draft: ListingDraft,
        *,
        request_hash: str,
        duplicate_fingerprint: str,
        idempotency_key: str | None,
    ) -> CreateListingResult:
        """Create listing and enqueue moderation job atomically, enforcing idempotency."""

    @abstractmethod
    def get_listing(self, listing_id: str) -> Listing | None:
        pass

    @abstractmethod
    def list_listings(
        self,
        *,
        seller_id: str | None = None,
        status: ListingStatus | None = None,
        limit: int = 20,
    ) -> list[Listing]:
        pass

    @abstractmethod
    def find_earlier_active_duplicate(
        self,
        listing: Listing,
        duplicate_fingerprint: str,
    ) -> str | None:
        """Return an earlier active listing ID by the same seller with matching fingerprint."""

    @abstractmethod
    def commit_automated_decision(
        self,
        listing_id: str,
        target_status: ListingStatus,
        decision: Decision,
        job_id: int,
    ) -> bool:
        """Commit phase-1 decision iff listing is still pending; marks job completed."""

    @abstractmethod
    def commit_human_decision(
        self,
        listing_id: str,
        target_status: ListingStatus,
        decision: Decision,
    ) -> HumanDecisionCommitResult:
        """Commit phase-2 decision iff listing is in needs_human."""

    @abstractmethod
    def ping(self) -> bool:
        pass


class JobQueue(ABC):
    """Durable async moderation job queue."""

    @abstractmethod
    def claim_next_job(self, lease_seconds: int) -> ModerationJob | None:
        pass

    @abstractmethod
    def schedule_retry(self, job_id: int, delay_seconds: float, error_message: str) -> None:
        pass

    @abstractmethod
    def mark_failed(self, job_id: int, error_message: str) -> None:
        pass

    @abstractmethod
    def mark_completed(self, job_id: int) -> None:
        pass
