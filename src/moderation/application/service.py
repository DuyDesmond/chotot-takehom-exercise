from __future__ import annotations

from dataclasses import dataclass

from moderation.application.errors import (
    IdempotencyConflictError,
    InvalidStateTransitionError,
    ListingNotFoundError,
    UnknownReferenceError,
)
from moderation.domain.hashing import (
    compute_duplicate_fingerprint,
    compute_request_hash,
)
from moderation.domain.models import (
    Decision,
    DecisionOutcome,
    HumanDecisionAction,
    Listing,
    ListingDraft,
    ListingStatus,
    Reason,
)
from moderation.ports.interfaces import ListingStore, SeedCatalog


@dataclass(frozen=True)
class SubmitListingResult:
    listing: Listing
    created: bool


class ListingService:
    """Application use cases for submitting, querying, and resolving listings."""

    def __init__(self, store: ListingStore, catalog: SeedCatalog) -> None:
        self._store = store
        self._catalog = catalog

    def submit_listing(
        self,
        draft: ListingDraft,
        *,
        idempotency_key: str | None = None,
    ) -> SubmitListingResult:
        if self._catalog.get_seller(draft.seller_id) is None:
            raise UnknownReferenceError(f"seller {draft.seller_id!r} does not exist")
        if self._catalog.get_category(draft.category_id) is None:
            raise UnknownReferenceError(f"category {draft.category_id!r} does not exist")

        cleaned_key = idempotency_key.strip() if idempotency_key is not None else None
        if cleaned_key == "":
            cleaned_key = None

        request_hash = compute_request_hash(draft)
        duplicate_fingerprint = compute_duplicate_fingerprint(
            draft.category_id,
            draft.title,
            draft.description,
        )

        result = self._store.create_listing(
            draft,
            request_hash=request_hash,
            duplicate_fingerprint=duplicate_fingerprint,
            idempotency_key=cleaned_key,
        )
        if result.conflict:
            raise IdempotencyConflictError(
                "submission key was already used with a different request body"
            )
        return SubmitListingResult(listing=result.listing, created=result.created)

    def get_listing(self, listing_id: str) -> Listing:
        listing = self._store.get_listing(listing_id)
        if listing is None:
            raise ListingNotFoundError(listing_id)
        return listing

    def list_listings(
        self,
        *,
        seller_id: str | None = None,
        status: ListingStatus | None = None,
        limit: int = 20,
    ) -> list[Listing]:
        return self._store.list_listings(
            seller_id=seller_id,
            status=status,
            limit=limit,
        )

    def apply_human_decision(
        self,
        listing_id: str,
        *,
        action: HumanDecisionAction,
        moderator_id: str,
        note: str | None = None,
    ) -> Listing:
        if action == HumanDecisionAction.APPROVE:
            target_status = ListingStatus.PUBLISHED
            outcome = DecisionOutcome.APPROVED
            rule_id = "HUMAN_APPROVE"
            verb = "approved"
        else:
            target_status = ListingStatus.REJECTED
            outcome = DecisionOutcome.REJECTED
            rule_id = "HUMAN_REJECT"
            verb = "rejected"

        cleaned_note = note.strip() if note else None
        message = f"{verb} by moderator {moderator_id}"
        if cleaned_note:
            message = f"{message}: {cleaned_note}"

        detail: dict[str, object] = {
            "moderator_id": moderator_id,
            "action": action.value,
        }
        if cleaned_note:
            detail["note"] = cleaned_note

        decision = Decision(
            outcome=outcome,
            reasons=(Reason(rule_id=rule_id, message=message, detail=detail),),
        )

        commit_result = self._store.commit_human_decision(
            listing_id,
            target_status,
            decision,
        )
        if commit_result.not_found:
            raise ListingNotFoundError(listing_id)
        if commit_result.conflict or commit_result.listing is None:
            raise InvalidStateTransitionError(listing_id)
        return commit_result.listing
