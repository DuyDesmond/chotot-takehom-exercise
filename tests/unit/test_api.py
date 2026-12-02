from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient

from moderation.adapters.seed.loader import JsonSeedCatalog
from moderation.api.app import create_app
from tests.unit.test_application import InMemoryStoreAndQueue

SEED_DIR = Path(__file__).resolve().parents[2] / "seed"


def _make_client(*, start_worker: bool = True) -> tuple[TestClient, InMemoryStoreAndQueue]:
    store = InMemoryStoreAndQueue()
    catalog = JsonSeedCatalog(SEED_DIR)
    app = create_app(
        store=store,
        queue=store,
        catalog=catalog,
        start_worker=start_worker,
    )
    return TestClient(app), store


def _poll_until_decided(client: TestClient, listing_id: str, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/v1/listings/{listing_id}")
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] != "pending":
            return data
        time.sleep(0.02)
    raise AssertionError(f"Listing {listing_id} remained pending after {timeout}s")


def test_probes_return_200_when_healthy_and_503_when_worker_stopped() -> None:
    client, _ = _make_client(start_worker=True)
    with client:
        assert client.get("/livez").status_code == 200
        assert client.get("/livez").json() == {"status": "ok"}
        assert client.get("/readyz").status_code == 200
        assert client.get("/readyz").json() == {"status": "ok"}

    client_no_worker, _ = _make_client(start_worker=False)
    with client_no_worker:
        assert client_no_worker.get("/livez").status_code == 200
        assert client_no_worker.get("/readyz").status_code == 503


def test_post_validation_returns_400_and_unknown_refs_return_422() -> None:
    client, _ = _make_client(start_worker=False)
    with client:
        # Missing required fields -> 400 (NOT FastAPI's default 422)
        bad = client.post("/v1/listings", json={"seller_id": "s-1002"})
        assert bad.status_code == 400
        assert "error" in bad.json()
        assert bad.json()["error"]["code"] == "invalid_request"

        # Negative price -> 400
        neg = client.post(
            "/v1/listings",
            json={
                "seller_id": "s-1002",
                "title": "Phone",
                "description": "Desc",
                "price_vnd": -1,
                "category_id": "c-phones",
            },
        )
        assert neg.status_code == 400

        # Unknown seller -> 422
        unknown_seller = client.post(
            "/v1/listings",
            json={
                "seller_id": "s-9999",
                "title": "Phone",
                "description": "Desc",
                "price_vnd": 6_000_000,
                "category_id": "c-phones",
            },
        )
        assert unknown_seller.status_code == 422
        assert unknown_seller.json()["error"]["code"] == "unknown_reference"


def test_post_returns_202_pending_and_worker_evaluates_asynchronously() -> None:
    client, _ = _make_client(start_worker=True)
    payload = {
        "seller_id": "s-1002",
        "title": "iPhone 14 Pro",
        "description": "Clean screen",
        "price_vnd": 6_000_000,
        "category_id": "c-phones",
    }
    with client:
        resp = client.post("/v1/listings", json=payload, headers={"Idempotency-Key": "k-1"})
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "pending"

        # Replay with same key & payload -> 200
        replay = client.post("/v1/listings", json=payload, headers={"Idempotency-Key": "k-1"})
        assert replay.status_code == 200
        assert replay.json()["id"] == body["id"]

        # Replay with same key & different payload -> 409
        conflict = client.post(
            "/v1/listings",
            json={**payload, "price_vnd": 7_000_000},
            headers={"Idempotency-Key": "k-1"},
        )
        assert conflict.status_code == 409

        decided = _poll_until_decided(client, body["id"])
        assert decided["status"] == "published"
        assert decided["decision"]["outcome"] == "approved"
        assert decided["decided_at"] is not None


def test_human_decision_and_list_filters() -> None:
    client, _ = _make_client(start_worker=True)
    with client:
        # s-1005 is unverified -> needs_human
        resp = client.post(
            "/v1/listings",
            json={
                "seller_id": "s-1005",
                "title": "MacBook Air M2",
                "description": "Almost new",
                "price_vnd": 18_000_000,
                "category_id": "c-laptops",
            },
        )
        assert resp.status_code == 202
        listing_id = resp.json()["id"]

        escalated = _poll_until_decided(client, listing_id)
        assert escalated["status"] == "needs_human"

        # Filter by status
        listed = client.get("/v1/listings", params={"status": "needs_human", "seller_id": "s-1005"})
        assert listed.status_code == 200
        assert [i["id"] for i in listed.json()["items"]] == [listing_id]

        # Approve -> 200
        approved = client.post(
            f"/v1/listings/{listing_id}/decision",
            json={"decision": "approve", "moderator_id": "mod-7", "note": "Looks legit"},
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "published"

        # Second decision -> 409
        second = client.post(
            f"/v1/listings/{listing_id}/decision",
            json={"decision": "reject", "moderator_id": "mod-8"},
        )
        assert second.status_code == 409

        # Unknown listing -> 404
        missing = client.post(
            "/v1/listings/lst-does-not-exist/decision",
            json={"decision": "approve", "moderator_id": "mod-8"},
        )
        assert missing.status_code == 404
