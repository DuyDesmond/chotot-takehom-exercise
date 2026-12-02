from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from moderation.adapters.postgres.store import PostgresStore
from moderation.adapters.seed.loader import JsonSeedCatalog
from moderation.api.app import create_app
from moderation.config import Settings
from moderation.domain.models import (
    Decision,
    DecisionOutcome,
    ListingStatus,
    Reason,
)

DATABASE_URL = os.environ.get("DATABASE_URL")
SEED_DIR = Path(os.environ.get("SEED_DIR", Path(__file__).resolve().parents[2] / "seed"))

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL is not set; skipping PostgreSQL integration tests",
)


@pytest.fixture()
def pg_store() -> PostgresStore:
    assert DATABASE_URL is not None
    store = PostgresStore(DATABASE_URL, min_size=2, max_size=20)
    store.open()
    store.ensure_schema()
    with store._pool.connection() as conn:  # noqa: SLF001 - test isolation cleanup
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE moderation_jobs, listings RESTART IDENTITY CASCADE")
        conn.commit()
    try:
        yield store
    finally:
        store.close()


@pytest.fixture()
def client(pg_store: PostgresStore) -> TestClient:
    settings = Settings(
        database_url=DATABASE_URL or "",
        seed_dir=SEED_DIR,
        worker_concurrency=2,
        worker_poll_interval_seconds=0.02,
    )
    app = create_app(
        settings=settings,
        store=pg_store,
        queue=pg_store,
        catalog=JsonSeedCatalog(SEED_DIR),
        start_worker=True,
    )
    with TestClient(app) as test_client:
        yield test_client


def _poll_until_decided(client: TestClient, listing_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/v1/listings/{listing_id}")
        assert resp.status_code == 200
        body = resp.json()
        if body["status"] != "pending":
            return body
        time.sleep(0.03)
    raise AssertionError(f"Listing {listing_id} stayed pending after {timeout}s")


def test_e2e_rules_r1_through_r5_and_precedence(client: TestClient) -> None:
    # 1. R1 overrides R4 (trusted seller s-1001 with banned keyword -> auto_rejected)
    r1 = client.post(
        "/v1/listings",
        json={
            "seller_id": "s-1001",
            "title": "Rolex Replica Classic",
            "description": "Nice watch",
            "price_vnd": 450_000,
            "category_id": "c-fashion",
        },
    )
    assert r1.status_code == 202
    d1 = _poll_until_decided(client, r1.json()["id"])
    assert d1["status"] == "auto_rejected"
    assert any(
        r["rule_id"] == "R1" and "replica" in r["message"].lower()
        for r in d1["decision"]["reasons"]
    )

    # 2. R5 overrides R4 (s-1005: trust_score=88, verified=false -> needs_human)
    r5 = client.post(
        "/v1/listings",
        json={
            "seller_id": "s-1005",
            "title": "iPhone 13",
            "description": "Original box",
            "price_vnd": 6_000_000,
            "category_id": "c-phones",
        },
    )
    assert r5.status_code == 202
    d5 = _poll_until_decided(client, r5.json()["id"])
    assert d5["status"] == "needs_human"
    assert [r["rule_id"] for r in d5["decision"]["reasons"]] == ["R5"]

    # 3. R4 at exact threshold (s-1006: trust_score=80, verified=true) bypasses R2
    r4 = client.post(
        "/v1/listings",
        json={
            "seller_id": "s-1006",
            "title": "Collector Phone",
            "description": "Rare sealed unit",
            "price_vnd": 99_000_000,
            "category_id": "c-phones",
        },
    )
    assert r4.status_code == 202
    d4 = _poll_until_decided(client, r4.json()["id"])
    assert d4["status"] == "published"
    assert [r["rule_id"] for r in d4["decision"]["reasons"]] == ["R4"]

    # 4. R3 duplicate detection for ordinary seller s-1002
    dup_payload = {
        "seller_id": "s-1002",
        "title": "ThinkPad X1 Carbon",
        "description": "16GB RAM 512GB SSD",
        "price_vnd": 18_000_000,
        "category_id": "c-laptops",
    }
    first = client.post("/v1/listings", json=dup_payload)
    assert first.status_code == 202
    first_decided = _poll_until_decided(client, first.json()["id"])
    assert first_decided["status"] == "published"

    second = client.post("/v1/listings", json=dup_payload)
    assert second.status_code == 202
    second_decided = _poll_until_decided(client, second.json()["id"])
    assert second_decided["status"] == "auto_rejected"
    assert any(r["rule_id"] == "R3" for r in second_decided["decision"]["reasons"])


def test_concurrent_idempotent_submissions_create_exactly_one_listing(
    client: TestClient,
) -> None:
    payload = {
        "seller_id": "s-1002",
        "title": "Honda Wave Alpha",
        "description": "Well maintained",
        "price_vnd": 18_000_000,
        "category_id": "c-motorbikes",
    }

    def send(_: int) -> tuple[int, str]:
        resp = client.post(
            "/v1/listings",
            json=payload,
            headers={"Idempotency-Key": "concurrent-key-1"},
        )
        return resp.status_code, resp.json()["id"]

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(send, range(12)))

    statuses = [s for s, _ in results]
    ids = {i for _, i in results}

    assert statuses.count(202) == 1
    assert statuses.count(200) == 11
    assert len(ids) == 1

    # Reusing the same key with a different body must return 409
    conflict = client.post(
        "/v1/listings",
        json={**payload, "price_vnd": 19_000_000},
        headers={"Idempotency-Key": "concurrent-key-1"},
    )
    assert conflict.status_code == 409


def test_concurrent_human_decisions_have_exactly_one_winner(
    client: TestClient,
) -> None:
    resp = client.post(
        "/v1/listings",
        json={
            "seller_id": "s-1004",
            "title": "Dining Table",
            "description": "Solid oak",
            "price_vnd": 2_500_000,
            "category_id": "c-furniture",
        },
    )
    listing_id = resp.json()["id"]
    escalated = _poll_until_decided(client, listing_id)
    assert escalated["status"] == "needs_human"

    def decide(idx: int) -> int:
        action = "approve" if idx % 2 == 0 else "reject"
        r = client.post(
            f"/v1/listings/{listing_id}/decision",
            json={"decision": action, "moderator_id": f"mod-{idx}"},
        )
        return r.status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        codes = list(pool.map(decide, range(10)))

    assert codes.count(200) == 1
    assert codes.count(409) == 9

    final = client.get(f"/v1/listings/{listing_id}").json()
    assert final["status"] in ("published", "rejected")


def test_stale_automated_commit_cannot_overwrite_committed_or_human_result(
    client: TestClient,
    pg_store: PostgresStore,
) -> None:
    resp = client.post(
        "/v1/listings",
        json={
            "seller_id": "s-1004",
            "title": "Office Chair",
            "description": "Ergonomic mesh",
            "price_vnd": 2_500_000,
            "category_id": "c-furniture",
        },
    )
    listing_id = resp.json()["id"]
    escalated = _poll_until_decided(client, listing_id)
    assert escalated["status"] == "needs_human"

    # Human approves
    approved = client.post(
        f"/v1/listings/{listing_id}/decision",
        json={"decision": "approve", "moderator_id": "mod-1"},
    )
    assert approved.status_code == 200

    # Simulated stale automated worker trying to commit auto_rejected after human resolution
    stale_decision = Decision(
        outcome=DecisionOutcome.REJECTED,
        reasons=(Reason(rule_id="R1", message="stale attempt"),),
    )
    committed = pg_store.commit_automated_decision(
        listing_id,
        ListingStatus.AUTO_REJECTED,
        stale_decision,
        job_id=999_999,
    )
    assert committed is False

    current = client.get(f"/v1/listings/{listing_id}").json()
    assert current["status"] == "published"
    assert current["decision"]["reasons"][0]["rule_id"] == "HUMAN_APPROVE"


def test_expired_lease_job_is_reclaimed_and_completed(pg_store: PostgresStore) -> None:
    # Create a listing without a running worker, simulate a crashed worker holding an expired lease
    settings = Settings(
        database_url=DATABASE_URL or "",
        seed_dir=SEED_DIR,
        worker_concurrency=1,
        worker_poll_interval_seconds=0.02,
    )
    app_no_worker = create_app(
        settings=settings,
        store=pg_store,
        queue=pg_store,
        catalog=JsonSeedCatalog(SEED_DIR),
        start_worker=False,
    )
    with TestClient(app_no_worker) as c1:
        created = c1.post(
            "/v1/listings",
            json={
                "seller_id": "s-1002",
                "title": "Galaxy S24",
                "description": "Sealed box",
                "price_vnd": 6_000_000,
                "category_id": "c-phones",
            },
        )
        assert created.status_code == 202
        listing_id = created.json()["id"]

    # Claim the job and immediately backdate its lease to simulate a worker crash
    job = pg_store.claim_next_job(lease_seconds=30)
    assert job is not None
    with pg_store._pool.connection() as conn:  # noqa: SLF001
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE moderation_jobs SET locked_until = NOW() - INTERVAL '10 seconds' WHERE id = %s",
                (job.id,),
            )
        conn.commit()

    # Now start an app with an active worker and verify it reclaims and finishes the job
    app_with_worker = create_app(
        settings=settings,
        store=pg_store,
        queue=pg_store,
        catalog=JsonSeedCatalog(SEED_DIR),
        start_worker=True,
    )
    with TestClient(app_with_worker) as c2:
        decided = _poll_until_decided(c2, listing_id)
        assert decided["status"] == "published"
