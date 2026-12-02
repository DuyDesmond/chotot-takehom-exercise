from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from moderation.domain.models import (
    Decision,
    DecisionOutcome,
    HumanDecisionAction,
    Listing,
    ListingDraft,
    ListingStatus,
    Reason,
)


class ListingRequestSchema(BaseModel):
    seller_id: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(max_length=5000)
    price_vnd: int = Field(ge=0)
    category_id: str = Field(min_length=1)

    @field_validator("price_vnd", mode="before")
    @classmethod
    def reject_bool_price(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("price_vnd must be an integer, not a boolean")
        return value

    def to_draft(self) -> ListingDraft:
        return ListingDraft(
            seller_id=self.seller_id,
            title=self.title,
            description=self.description,
            price_vnd=self.price_vnd,
            category_id=self.category_id,
        )


class ListingAcceptedSchema(BaseModel):
    id: str
    status: ListingStatus


class ReasonSchema(BaseModel):
    rule_id: str
    message: str
    detail: dict[str, Any] | None = None

    @classmethod
    def from_domain(cls, reason: Reason) -> ReasonSchema:
        return cls(
            rule_id=reason.rule_id,
            message=reason.message,
            detail=reason.detail,
        )


class DecisionSchema(BaseModel):
    outcome: DecisionOutcome
    reasons: list[ReasonSchema]

    @classmethod
    def from_domain(cls, decision: Decision) -> DecisionSchema:
        return cls(
            outcome=decision.outcome,
            reasons=[ReasonSchema.from_domain(r) for r in decision.reasons],
        )


class ListingSchema(BaseModel):
    id: str
    seller_id: str
    title: str
    description: str
    price_vnd: int
    category_id: str
    status: ListingStatus
    created_at: datetime
    decided_at: datetime | None = None
    decision: DecisionSchema | None = None

    @classmethod
    def from_domain(cls, listing: Listing) -> ListingSchema:
        return cls(
            id=listing.id,
            seller_id=listing.seller_id,
            title=listing.title,
            description=listing.description,
            price_vnd=listing.price_vnd,
            category_id=listing.category_id,
            status=listing.status,
            created_at=listing.created_at,
            decided_at=listing.decided_at,
            decision=(
                DecisionSchema.from_domain(listing.decision)
                if listing.decision is not None
                else None
            ),
        )


class ListingListSchema(BaseModel):
    items: list[ListingSchema]


class HumanDecisionRequestSchema(BaseModel):
    decision: HumanDecisionAction
    moderator_id: str = Field(min_length=1)
    note: str | None = None


class ProbeStatusSchema(BaseModel):
    status: str


class ErrorDetailSchema(BaseModel):
    code: str
    message: str


class ErrorResponseSchema(BaseModel):
    error: ErrorDetailSchema
