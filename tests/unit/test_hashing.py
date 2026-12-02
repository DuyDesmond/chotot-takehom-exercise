from moderation.domain.hashing import (
    compute_duplicate_fingerprint,
    compute_request_hash,
    normalize_text,
    strip_diacritics,
)
from moderation.domain.models import ListingDraft


def test_normalize_text_collapses_whitespace_and_lowercases() -> None:
    assert normalize_text("  iPhone   15\tPro\nMax  ") == "iphone 15 pro max"


def test_strip_diacritics_handles_vietnamese() -> None:
    assert strip_diacritics("Hàng Giả Đẹp") == "Hang Gia Dep"


def test_request_hash_is_deterministic_and_field_sensitive() -> None:
    base = ListingDraft(
        seller_id="s-1002",
        title="iPhone 14",
        description="Good condition",
        price_vnd=6_000_000,
        category_id="c-phones",
    )
    same = ListingDraft(
        seller_id="s-1002",
        title="iPhone 14",
        description="Good condition",
        price_vnd=6_000_000,
        category_id="c-phones",
    )
    different_price = ListingDraft(
        seller_id="s-1002",
        title="iPhone 14",
        description="Good condition",
        price_vnd=6_500_000,
        category_id="c-phones",
    )

    assert compute_request_hash(base) == compute_request_hash(same)
    assert compute_request_hash(base) != compute_request_hash(different_price)


def test_duplicate_fingerprint_normalizes_whitespace_and_case() -> None:
    fp1 = compute_duplicate_fingerprint("c-phones", "iPhone 14", "Mint  condition")
    fp2 = compute_duplicate_fingerprint("c-phones", "  iphone   14 ", "mint condition\n")
    fp3 = compute_duplicate_fingerprint("c-laptops", "iPhone 14", "Mint condition")

    assert fp1 == fp2
    assert fp1 != fp3
