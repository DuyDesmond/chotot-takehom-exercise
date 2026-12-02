from __future__ import annotations

from abc import ABC, abstractmethod
import re
from typing import Iterable

from moderation.domain.hashing import strip_diacritics
from moderation.domain.models import (
    Decision,
    DecisionOutcome,
    EvaluationContext,
    ListingStatus,
    ModerationResult,
    Reason,
)

TRUST_SCORE_THRESHOLD = 80
PRICE_UPPER_MULTIPLIER = 3
PRICE_LOWER_DIVISOR = 3


class Rule(ABC):
    """Single moderation rule operating purely on an EvaluationContext."""

    rule_id: str

    @abstractmethod
    def evaluate(self, ctx: EvaluationContext) -> list[Reason]:
        """Return zero or more reasons if the rule fires."""


class BannedKeywordRule(Rule):
    """R1: Case-insensitive, word-boundary match against banned keywords."""

    rule_id = "R1"

    def __init__(self, keywords: Iterable[str]) -> None:
        self._patterns: list[tuple[str, re.Pattern[str]]] = []
        for raw_term in keywords:
            term = raw_term.strip()
            if not term:
                continue
            # Match flexible internal whitespace for multi-word terms like "hang gia".
            parts = [re.escape(part) for part in term.split()]
            pattern = re.compile(r"\b" + r"\s+".join(parts) + r"\b", re.IGNORECASE)
            self._patterns.append((term, pattern))

    def evaluate(self, ctx: EvaluationContext) -> list[Reason]:
        reasons: list[Reason] = []
        fields = (
            ("title", ctx.listing.title),
            ("description", ctx.listing.description),
        )
        for field_name, raw_value in fields:
            folded_value = strip_diacritics(raw_value)
            for term, pattern in self._patterns:
                if pattern.search(raw_value) or pattern.search(folded_value):
                    # openapi.yaml requires the matched seed term verbatim (ignoring case) in message.
                    reasons.append(
                        Reason(
                            rule_id=self.rule_id,
                            message=f'{field_name} contains banned term "{term}"',
                            detail={"field": field_name, "term": term},
                        )
                    )
        return reasons


class PriceAnomalyRule(Rule):
    """R2: Escalate if price > 3x median or price < median / 3 (exact integer math)."""

    rule_id = "R2"

    def evaluate(self, ctx: EvaluationContext) -> list[Reason]:
        price = ctx.listing.price_vnd
        median = ctx.category.median_price_vnd
        if median <= 0:
            return []

        if price > median * PRICE_UPPER_MULTIPLIER:
            return [
                Reason(
                    rule_id=self.rule_id,
                    message=(
                        f"price {price:,} VND exceeds 3x category median "
                        f"({median:,} VND) for {ctx.category.name}"
                    ),
                    detail={
                        "price_vnd": price,
                        "median_price_vnd": median,
                        "bound": "above_upper",
                        "upper_threshold_vnd": median * PRICE_UPPER_MULTIPLIER,
                    },
                )
            ]

        if price * PRICE_LOWER_DIVISOR < median:
            return [
                Reason(
                    rule_id=self.rule_id,
                    message=(
                        f"price {price:,} VND is below one-third of category median "
                        f"({median:,} VND) for {ctx.category.name}"
                    ),
                    detail={
                        "price_vnd": price,
                        "median_price_vnd": median,
                        "bound": "below_lower",
                    },
                )
            ]

        return []


class DuplicateListingRule(Rule):
    """R3: Reject if the same seller already has an earlier active identical listing."""

    rule_id = "R3"

    def evaluate(self, ctx: EvaluationContext) -> list[Reason]:
        if ctx.duplicate_listing_id is None:
            return []
        return [
            Reason(
                rule_id=self.rule_id,
                message=(
                    f"duplicate of active listing {ctx.duplicate_listing_id} "
                    f"by seller {ctx.seller.id}"
                ),
                detail={"duplicate_listing_id": ctx.duplicate_listing_id},
            )
        ]


class TrustedSellerRule(Rule):
    """R4: Sellers with trust_score >= 80 qualify for moderation bypass."""

    rule_id = "R4"

    def evaluate(self, ctx: EvaluationContext) -> list[Reason]:
        if ctx.seller.trust_score >= TRUST_SCORE_THRESHOLD:
            return [
                Reason(
                    rule_id=self.rule_id,
                    message=(
                        f"trusted seller {ctx.seller.id} "
                        f"(trust_score={ctx.seller.trust_score} >= {TRUST_SCORE_THRESHOLD}) "
                        "bypassed standard checks"
                    ),
                    detail={
                        "seller_id": ctx.seller.id,
                        "trust_score": ctx.seller.trust_score,
                        "threshold": TRUST_SCORE_THRESHOLD,
                    },
                )
            ]
        return []


class UnverifiedSellerRule(Rule):
    """R5: Unverified sellers must be reviewed by a human moderator."""

    rule_id = "R5"

    def evaluate(self, ctx: EvaluationContext) -> list[Reason]:
        if not ctx.seller.verified:
            return [
                Reason(
                    rule_id=self.rule_id,
                    message=f"seller {ctx.seller.id} is unverified and requires human review",
                    detail={"seller_id": ctx.seller.id, "verified": False},
                )
            ]
        return []


class RuleEngine:
    """Evaluates R1-R5 with explicit precedence (see ASSUMPTIONS.md).

    Precedence:
    1. R1 (banned keywords) always runs and overrides R4.
    2. R5 (unverified seller) always runs and overrides R4.
    3. R4 (trusted seller) bypasses R2 and R3 when neither R1 nor R5 fired.
    4. Otherwise R2 and R3 run; outcome priority is rejected > escalated > approved.
    """

    def __init__(self, banned_keywords: Iterable[str]) -> None:
        self._r1 = BannedKeywordRule(banned_keywords)
        self._r2 = PriceAnomalyRule()
        self._r3 = DuplicateListingRule()
        self._r4 = TrustedSellerRule()
        self._r5 = UnverifiedSellerRule()

    def evaluate(self, ctx: EvaluationContext) -> ModerationResult:
        r1_reasons = self._r1.evaluate(ctx)
        r5_reasons = self._r5.evaluate(ctx)
        r4_reasons = self._r4.evaluate(ctx)

        if r4_reasons and not r1_reasons and not r5_reasons:
            return ModerationResult(
                target_status=ListingStatus.PUBLISHED,
                decision=Decision(
                    outcome=DecisionOutcome.APPROVED,
                    reasons=tuple(r4_reasons),
                ),
                bypassed_rules=("R2", "R3"),
            )

        r2_reasons = self._r2.evaluate(ctx)
        r3_reasons = self._r3.evaluate(ctx)

        all_reasons = tuple(r1_reasons + r3_reasons + r2_reasons + r5_reasons)

        if r1_reasons or r3_reasons:
            return ModerationResult(
                target_status=ListingStatus.AUTO_REJECTED,
                decision=Decision(
                    outcome=DecisionOutcome.REJECTED,
                    reasons=all_reasons,
                ),
            )

        if r2_reasons or r5_reasons:
            return ModerationResult(
                target_status=ListingStatus.NEEDS_HUMAN,
                decision=Decision(
                    outcome=DecisionOutcome.ESCALATED,
                    reasons=all_reasons,
                ),
            )

        return ModerationResult(
            target_status=ListingStatus.PUBLISHED,
            decision=Decision(
                outcome=DecisionOutcome.APPROVED,
                reasons=(
                    Reason(
                        rule_id="AUTO_APPROVE",
                        message="listing passed all automated moderation checks",
                    ),
                ),
            ),
        )
