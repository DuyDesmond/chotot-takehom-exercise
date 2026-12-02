from pathlib import Path

import pytest

from moderation.adapters.seed.loader import JsonSeedCatalog

SEED_DIR = Path(__file__).resolve().parents[2] / "seed"


def test_json_seed_catalog_loads_starter_seed_files() -> None:
    catalog = JsonSeedCatalog(SEED_DIR)

    s1001 = catalog.get_seller("s-1001")
    assert s1001 is not None
    assert s1001.trust_score == 92
    assert s1001.verified is True

    s1005 = catalog.get_seller("s-1005")
    assert s1005 is not None
    assert s1005.trust_score == 88
    assert s1005.verified is False

    assert catalog.get_seller("s-unknown") is None

    phones = catalog.get_category("c-phones")
    assert phones is not None
    assert phones.median_price_vnd == 6_000_000
    assert catalog.get_category("c-unknown") is None

    keywords = catalog.banned_keywords()
    assert "replica" in keywords
    assert "hang gia" in keywords


def test_json_seed_catalog_fails_fast_when_dir_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        JsonSeedCatalog(tmp_path / "missing")
