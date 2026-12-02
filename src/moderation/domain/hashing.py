from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from moderation.domain.models import ListingDraft

_WHITESPACE_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Lowercase and collapse whitespace for deterministic comparisons."""
    return _WHITESPACE_RE.sub(" ", text.strip()).lower()


def strip_diacritics(text: str) -> str:
    """Fold Unicode accents (including Vietnamese đ/Đ) to ASCII equivalents."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFKD", replaced)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def compute_request_hash(draft: ListingDraft) -> str:
    """Deterministic SHA-256 hash over canonical ListingRequest fields."""
    canonical = json.dumps(
        {
            "seller_id": draft.seller_id,
            "title": draft.title,
            "description": draft.description,
            "price_vnd": draft.price_vnd,
            "category_id": draft.category_id,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_duplicate_fingerprint(
    category_id: str,
    title: str,
    description: str,
) -> str:
    """Fingerprint used by R3 to detect duplicate listings from the same seller."""
    canonical = json.dumps(
        {
            "category_id": category_id,
            "title": normalize_text(title),
            "description": normalize_text(description),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
