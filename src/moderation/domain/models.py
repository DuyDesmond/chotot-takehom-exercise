from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class ListingStatus(str, Enum):
    PENDING = "pending"
    AUTO_APPROVED = "auto_approved"
    AUTO_REJECTED = "auto_rejected"
    NEEDS_HUMAN = "needs_human"
    PUBLISHED = "published"
    REJECTED = "rejected"
    EXPIRED = "expired"


ACTIVE_LISTING_STATUSES: frozenset[ListingStatus] = frozenset(
    {
        ListingStatus.PENDING,
        ListingStatus.AUTO_APPROVED,
        ListingStatus.NEEDS_HUMAN,
        ListingStatus.PUBLISHED,
    }
)


class DecisionOutcome(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    ESCALATED = "escalated"


class HumanDecisionAction(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


@dataclass(frozen=True)
class Seller:
    id: str
    name: str
    trust_score: int
    verified: bool
    note: str = ""


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    median_price_vnd: int


@dataclass(frozen=True)
class Reason:
    rule_id: str
    message: str
    detail: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "rule_id": self.rule_id,
            "message": self.message,
        }
        if self.detail is not None:
            payload["detail"] = self.detail
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Reason:
        return cls(
            rule_id=str(data["rule_id"]),
            message=str(data["message"]),
            detail=data.get("detail"),
        )


@dataclass(frozen=True)
class Decision:
    outcome: DecisionOutcome
    reasons: tuple[Reason, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "reasons": [r.to_dict() for r in self.reasons],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Decision:
        return cls(
            outcome=DecisionOutcome(data["outcome"]),
            reasons=tuple(Reason.from_dict(r) for r in data.get("reasons", [])),
        )


@dataclass(frozen=True)
class ListingDraft:
    seller_id: str
    title: str
    description: str
    price_vnd: int
    category_id: str


@dataclass(frozen=True)
class Listing:
    id: str
    seller_id: str
    title: str
    description: str
    price_vnd: int
    category_id: str
    status: ListingStatus
    created_at: datetime
    decided_at: datetime | None = None
    decision: Decision | None = None


@dataclass(frozen=True)
class EvaluationContext:
    listing: Listing
    seller: Seller
    category: Category
    duplicate_listing_id: str | None = None


@dataclass(frozen=True)
class ModerationResult:
    target_status: ListingStatus
    decision: Decision
    bypassed_rules: tuple[str, ...] = field(default_factory=tuple)
