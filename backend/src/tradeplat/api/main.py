"""FastAPI application: health endpoints only in Phase 0 (P0-5).

- ``GET /healthz``: liveness. The process is up. Touches nothing else.
- ``GET /readyz``: readiness. 200 only if the database answers; otherwise 503.
  Error details are logged (redacted), never returned to the caller.

Startup loads settings first, so an invalid config (e.g. ``TRADING_MODE=live``)
stops the app before it serves anything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from tradeplat.config import get_settings
from tradeplat.db import get_engine, ping
from tradeplat.logging import configure_logging, get_logger, register_secrets

log = get_logger(__name__)


def create_app(engine_factory: Callable[[], Engine] = get_engine) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings = get_settings()  # raises on bad config: fail fast
        configure_logging(settings.LOG_LEVEL)
        register_secrets(settings.secret_values())
        app.state.engine = engine_factory()
        log.info("startup", trading_mode=settings.TRADING_MODE)
        try:
            yield
        finally:
            app.state.engine.dispose()
            log.info("shutdown")

    app = FastAPI(title="tradeplat", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        try:
            await run_in_threadpool(ping, request.app.state.engine)
        except Exception as exc:
            log.warning("readyz.db_unavailable", error=str(exc), error_type=type(exc).__name__)
            return JSONResponse({"status": "unavailable", "checks": {"db": "down"}}, 503)
        return JSONResponse({"status": "ready", "checks": {"db": "up"}}, 200)

    return app


app = create_app()
