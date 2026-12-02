from __future__ import annotations


class ApplicationError(Exception):
    """Base error with stable API error code and human-readable message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class UnknownReferenceError(ApplicationError):
    """Raised when seller_id or category_id does not exist in seed data (HTTP 422)."""

    def __init__(self, message: str) -> None:
        super().__init__(code="unknown_reference", message=message)


class IdempotencyConflictError(ApplicationError):
    """Raised when an idempotency key is reused with a different request body (HTTP 409)."""

    def __init__(self, message: str) -> None:
        super().__init__(code="idempotency_conflict", message=message)


class ListingNotFoundError(ApplicationError):
    """Raised when a listing ID does not exist (HTTP 404)."""

    def __init__(self, listing_id: str) -> None:
        super().__init__(code="not_found", message=f"listing {listing_id} not found")


class InvalidStateTransitionError(ApplicationError):
    """Raised when a human decision targets a listing not in needs_human (HTTP 409)."""

    def __init__(self, listing_id: str) -> None:
        super().__init__(
            code="invalid_state",
            message=f"listing {listing_id} is not awaiting human review",
        )
