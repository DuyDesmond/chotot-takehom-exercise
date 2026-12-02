from __future__ import annotations

import json
from pathlib import Path

from moderation.domain.models import Category, Seller
from moderation.ports.interfaces import SeedCatalog


class JsonSeedCatalog(SeedCatalog):
    """Loads sellers, categories, and banned keywords from the seed/ directory."""

    def __init__(self, seed_dir: Path) -> None:
        self._seed_dir = seed_dir
        self._sellers: dict[str, Seller] = self._load_sellers(seed_dir / "sellers.json")
        self._categories: dict[str, Category] = self._load_categories(
            seed_dir / "categories.json"
        )
        self._banned_keywords: tuple[str, ...] = self._load_keywords(
            seed_dir / "banned_keywords.json"
        )

    @staticmethod
    def _read_json(path: Path) -> object:
        if not path.is_file():
            raise FileNotFoundError(f"Required seed file not found: {path}")
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def _load_sellers(self, path: Path) -> dict[str, Seller]:
        raw = self._read_json(path)
        if not isinstance(raw, list) or not raw:
            raise ValueError(f"Seed file {path} must contain a non-empty JSON array")
        sellers: dict[str, Seller] = {}
        for item in raw:
            seller = Seller(
                id=str(item["id"]),
                name=str(item["name"]),
                trust_score=int(item["trust_score"]),
                verified=bool(item["verified"]),
                note=str(item.get("note", "")),
            )
            sellers[seller.id] = seller
        return sellers

    def _load_categories(self, path: Path) -> dict[str, Category]:
        raw = self._read_json(path)
        if not isinstance(raw, list) or not raw:
            raise ValueError(f"Seed file {path} must contain a non-empty JSON array")
        categories: dict[str, Category] = {}
        for item in raw:
            category = Category(
                id=str(item["id"]),
                name=str(item["name"]),
                median_price_vnd=int(item["median_price_vnd"]),
            )
            categories[category.id] = category
        return categories

    def _load_keywords(self, path: Path) -> tuple[str, ...]:
        raw = self._read_json(path)
        if not isinstance(raw, list) or not raw:
            raise ValueError(f"Seed file {path} must contain a non-empty JSON array")
        keywords = tuple(str(term).strip() for term in raw if str(term).strip())
        if not keywords:
            raise ValueError(f"Seed file {path} contains no usable keywords")
        return keywords

    def get_seller(self, seller_id: str) -> Seller | None:
        return self._sellers.get(seller_id)

    def get_category(self, category_id: str) -> Category | None:
        return self._categories.get(category_id)

    def banned_keywords(self) -> tuple[str, ...]:
        return self._banned_keywords
