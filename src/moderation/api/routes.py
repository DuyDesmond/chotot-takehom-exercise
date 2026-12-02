from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse

from moderation.api.schemas import (
    HumanDecisionRequestSchema,
    ListingAcceptedSchema,
    ListingListSchema,
    ListingRequestSchema,
    ListingSchema,
    ProbeStatusSchema,
)
from moderation.application.service import ListingService
from moderation.application.worker import ModerationWorker
from moderation.domain.models import ListingStatus
from moderation.ports.interfaces import ListingStore

router = APIRouter()


def _get_service(request: Request) -> ListingService:
    return request.app.state.listing_service


def _get_store(request: Request) -> ListingStore:
    return request.app.state.store


def _get_worker(request: Request) -> ModerationWorker:
    return request.app.state.worker


@router.get("/livez", response_model=ProbeStatusSchema)
def livez() -> ProbeStatusSchema:
    return ProbeStatusSchema(status="ok")


@router.get("/readyz", response_model=ProbeStatusSchema)
def readyz(request: Request) -> Response:
    store = _get_store(request)
    worker = _get_worker(request)
    if store.ping() and worker.is_healthy():
        return JSONResponse(status_code=status.HTTP_200_OK, content={"status": "ok"})
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "unavailable"},
    )


@router.post("/v1/listings", response_model=ListingAcceptedSchema)
def create_listing(
    body: ListingRequestSchema,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ListingAcceptedSchema:
    service = _get_service(request)
    result = service.submit_listing(body.to_draft(), idempotency_key=idempotency_key)
    response.status_code = (
        status.HTTP_202_ACCEPTED if result.created else status.HTTP_200_OK
    )
    return ListingAcceptedSchema(id=result.listing.id, status=result.listing.status)


@router.get("/v1/listings", response_model=ListingListSchema)
def list_listings(
    request: Request,
    seller_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[ListingStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ListingListSchema:
    service = _get_service(request)
    items = service.list_listings(
        seller_id=seller_id,
        status=status_filter,
        limit=limit,
    )
    return ListingListSchema(items=[ListingSchema.from_domain(i) for i in items])


@router.get("/v1/listings/{listing_id}", response_model=ListingSchema)
def get_listing(listing_id: str, request: Request) -> ListingSchema:
    service = _get_service(request)
    listing = service.get_listing(listing_id)
    return ListingSchema.from_domain(listing)


@router.post("/v1/listings/{listing_id}/decision", response_model=ListingSchema)
def submit_human_decision(
    listing_id: str,
    body: HumanDecisionRequestSchema,
    request: Request,
) -> ListingSchema:
    service = _get_service(request)
    listing = service.apply_human_decision(
        listing_id,
        action=body.decision,
        moderator_id=body.moderator_id,
        note=body.note,
    )
    return ListingSchema.from_domain(listing)
