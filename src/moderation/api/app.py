from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from moderation.adapters.seed.loader import JsonSeedCatalog
from moderation.api.routes import router
from moderation.application.errors import (
    IdempotencyConflictError,
    InvalidStateTransitionError,
    ListingNotFoundError,
    UnknownReferenceError,
)
from moderation.application.service import ListingService
from moderation.application.worker import ModerationWorker
from moderation.config import Settings
from moderation.domain.rules import RuleEngine
from moderation.ports.interfaces import JobQueue, ListingStore, SeedCatalog

logger = logging.getLogger(__name__)


def _error_response(http_status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"code": code, "message": message}},
    )


def create_app(
    *,
    settings: Settings | None = None,
    store: ListingStore | None = None,
    queue: JobQueue | None = None,
    catalog: SeedCatalog | None = None,
    worker: ModerationWorker | None = None,
    start_worker: bool = True,
) -> FastAPI:
    resolved_settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned_pg_store = None

        active_catalog = catalog or JsonSeedCatalog(resolved_settings.seed_dir)
        if store is not None:
            active_store = store
            active_queue = queue if queue is not None else store  # type: ignore[assignment]
        else:
            from moderation.adapters.postgres.store import PostgresStore

            owned_pg_store = PostgresStore(
                resolved_settings.database_url,
                max_job_attempts=resolved_settings.max_job_attempts,
            )
            owned_pg_store.open()
            owned_pg_store.ensure_schema()
            active_store = owned_pg_store
            active_queue = owned_pg_store

        active_worker = worker or ModerationWorker(
            active_store,
            active_queue,
            active_catalog,
            RuleEngine(active_catalog.banned_keywords()),
            concurrency=resolved_settings.worker_concurrency,
            poll_interval_seconds=resolved_settings.worker_poll_interval_seconds,
            lease_seconds=resolved_settings.worker_lease_seconds,
        )

        app.state.store = active_store
        app.state.catalog = active_catalog
        app.state.listing_service = ListingService(active_store, active_catalog)
        app.state.worker = active_worker

        if start_worker:
            active_worker.start()

        try:
            yield
        finally:
            if start_worker:
                active_worker.stop()
            if owned_pg_store is not None:
                owned_pg_store.close()

    app = FastAPI(
        title="Listing Moderation Service",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.include_router(router)

    # openapi.yaml requires 400 for malformed/invalid request bodies and reserves
    # 422 exclusively for unknown seller/category references.
    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        return _error_response(
            status.HTTP_400_BAD_REQUEST,
            "invalid_request",
            details or "malformed or invalid request",
        )

    @app.exception_handler(UnknownReferenceError)
    async def unknown_reference_handler(
        _request: Request, exc: UnknownReferenceError
    ) -> JSONResponse:
        return _error_response(422, exc.code, exc.message)

    @app.exception_handler(IdempotencyConflictError)
    async def idempotency_conflict_handler(
        _request: Request, exc: IdempotencyConflictError
    ) -> JSONResponse:
        return _error_response(status.HTTP_409_CONFLICT, exc.code, exc.message)

    @app.exception_handler(InvalidStateTransitionError)
    async def invalid_state_handler(
        _request: Request, exc: InvalidStateTransitionError
    ) -> JSONResponse:
        return _error_response(status.HTTP_409_CONFLICT, exc.code, exc.message)

    @app.exception_handler(ListingNotFoundError)
    async def not_found_handler(
        _request: Request, exc: ListingNotFoundError
    ) -> JSONResponse:
        return _error_response(status.HTTP_404_NOT_FOUND, exc.code, exc.message)

    return app
