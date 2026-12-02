from datetime import datetime, timezone

import pytest

from moderation.domain.models import (
    Category,
    DecisionOutcome,
    EvaluationContext,
    Listing,
    ListingStatus,
    Seller,
)
from moderation.domain.rules import RuleEngine

SEED_KEYWORDS = ["replica", "fake", "counterfeit", "stolen", "hang gia", "hang nhai"]
PHONE_CATEGORY = Category(id="c-phones", name="Mobile Phones", median_price_vnd=6_000_000)


def _make_listing(
    *,
    seller_id: str = "s-1002",
    title: str = "iPhone 14 Pro",
    description: str = "Used, clean screen",
    price_vnd: int = 6_000_000,
    category_id: str = "c-phones",
) -> Listing:
    return Listing(
        id="lst-1",
        seller_id=seller_id,
        title=title,
        description=description,
        price_vnd=price_vnd,
        category_id=category_id,
        status=ListingStatus.PENDING,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def _engine() -> RuleEngine:
    return RuleEngine(SEED_KEYWORDS)


def test_clean_ordinary_seller_is_published() -> None:
    seller = Seller(id="s-1002", name="Tran Thi B", trust_score=64, verified=True)
    ctx = EvaluationContext(listing=_make_listing(), seller=seller, category=PHONE_CATEGORY)

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.PUBLISHED
    assert result.decision.outcome == DecisionOutcome.APPROVED
    assert len(result.decision.reasons) == 1
    assert result.decision.reasons[0].rule_id == "AUTO_APPROVE"


@pytest.mark.parametrize(
    ("title", "description", "expected_term"),
    [
        ("Rolex REPLICA watch", "Great condition", "replica"),
        ("iPhone 14", "100% not fake, trust me", "fake"),
        ("AirPods", "Ban hang  gia gia re", "hang gia"),
        ("Giày thể thao", "Cam kết không phải hàng nhái", "hang nhai"),
    ],
)
def test_r1_banned_keyword_rejects_with_verbatim_term_in_message(
    title: str, description: str, expected_term: str
) -> None:
    seller = Seller(id="s-1002", name="Tran Thi B", trust_score=64, verified=True)
    ctx = EvaluationContext(
        listing=_make_listing(title=title, description=description),
        seller=seller,
        category=PHONE_CATEGORY,
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.AUTO_REJECTED
    assert result.decision.outcome == DecisionOutcome.REJECTED
    r1_reasons = [r for r in result.decision.reasons if r.rule_id == "R1"]
    assert r1_reasons
    assert any(expected_term in r.message.lower() for r in r1_reasons)


def test_r1_enforces_word_boundaries() -> None:
    seller = Seller(id="s-1002", name="Tran Thi B", trust_score=64, verified=True)
    ctx = EvaluationContext(
        listing=_make_listing(title="Faked patina vintage case", description="Replicant art"),
        seller=seller,
        category=PHONE_CATEGORY,
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.PUBLISHED
    assert result.decision.outcome == DecisionOutcome.APPROVED


def test_r1_overrides_r4_trusted_seller() -> None:
    trusted = Seller(id="s-1001", name="Nguyen Van A", trust_score=92, verified=True)
    ctx = EvaluationContext(
        listing=_make_listing(seller_id=trusted.id, title="Stolen iPhone 15"),
        seller=trusted,
        category=PHONE_CATEGORY,
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.AUTO_REJECTED
    assert result.decision.outcome == DecisionOutcome.REJECTED
    assert any(r.rule_id == "R1" and "stolen" in r.message.lower() for r in result.decision.reasons)


def test_r5_overrides_r4_for_unverified_high_trust_seller() -> None:
    # Mirrors seed seller s-1005: trust_score=88, verified=False
    seller = Seller(id="s-1005", name="Hoang Van E", trust_score=88, verified=False)
    ctx = EvaluationContext(
        listing=_make_listing(seller_id=seller.id),
        seller=seller,
        category=PHONE_CATEGORY,
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.NEEDS_HUMAN
    assert result.decision.outcome == DecisionOutcome.ESCALATED
    assert [r.rule_id for r in result.decision.reasons] == ["R5"]


def test_r4_trusted_verified_seller_at_exact_threshold_bypasses_r2_and_r3() -> None:
    # Mirrors seed seller s-1006: trust_score=80, verified=True
    seller = Seller(id="s-1006", name="Vo Thi F", trust_score=80, verified=True)
    ctx = EvaluationContext(
        listing=_make_listing(seller_id=seller.id, price_vnd=50_000_000),
        seller=seller,
        category=PHONE_CATEGORY,
        duplicate_listing_id="lst-existing",
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.PUBLISHED
    assert result.decision.outcome == DecisionOutcome.APPROVED
    assert [r.rule_id for r in result.decision.reasons] == ["R4"]
    assert result.bypassed_rules == ("R2", "R3")


def test_seller_one_below_trust_threshold_does_not_bypass() -> None:
    # Mirrors seed seller s-1007: trust_score=79, verified=True
    seller = Seller(id="s-1007", name="Dang Van G", trust_score=79, verified=True)
    ctx = EvaluationContext(
        listing=_make_listing(seller_id=seller.id, price_vnd=50_000_000),
        seller=seller,
        category=PHONE_CATEGORY,
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.NEEDS_HUMAN
    assert result.decision.outcome == DecisionOutcome.ESCALATED
    assert [r.rule_id for r in result.decision.reasons] == ["R2"]


@pytest.mark.parametrize(
    ("price_vnd", "expected_status"),
    [
        (18_000_000, ListingStatus.PUBLISHED),  # exact 3x median -> allowed
        (18_000_001, ListingStatus.NEEDS_HUMAN),  # > 3x median -> R2
        (2_000_000, ListingStatus.PUBLISHED),  # exact 1/3 median -> allowed
        (1_999_999, ListingStatus.NEEDS_HUMAN),  # < 1/3 median -> R2
        (0, ListingStatus.NEEDS_HUMAN),  # 0 VND -> < 1/3 median -> R2
    ],
)
def test_r2_price_anomaly_exact_boundaries(
    price_vnd: int, expected_status: ListingStatus
) -> None:
    seller = Seller(id="s-1002", name="Tran Thi B", trust_score=64, verified=True)
    ctx = EvaluationContext(
        listing=_make_listing(price_vnd=price_vnd),
        seller=seller,
        category=PHONE_CATEGORY,
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == expected_status


def test_r3_duplicate_rejects_and_collects_all_reasons() -> None:
    seller = Seller(id="s-1004", name="Pham Thi D", trust_score=70, verified=False)
    ctx = EvaluationContext(
        listing=_make_listing(seller_id=seller.id, price_vnd=100_000),
        seller=seller,
        category=PHONE_CATEGORY,
        duplicate_listing_id="lst-0",
    )

    result = _engine().evaluate(ctx)

    assert result.target_status == ListingStatus.AUTO_REJECTED
    assert result.decision.outcome == DecisionOutcome.REJECTED
    rule_ids = {r.rule_id for r in result.decision.reasons}
    assert rule_ids == {"R2", "R3", "R5"}
