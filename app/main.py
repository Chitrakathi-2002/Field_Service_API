import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from app.api.v1.router import api_router
from app.core import metrics
from app.core.config import settings
from app.core.database import engine
from app.core.exceptions import (
    AppException,
    app_exception_handler,
    database_error_handler,
    integrity_error_handler,
    unhandled_exception_handler,
)
from app.core.logging import RequestContextMiddleware, configure_logging

logger = logging.getLogger("app.lifecycle")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info(
        "API starting",
        extra={"version": settings.app_version, "metrics_port": settings.metrics_port},
    )
    metrics.bind_pool_metrics(engine)
    metrics.start_metrics_server(
        settings.metrics_port,
        service=settings.service_name,
        version=settings.app_version,
        environment=settings.app_env,
    )
    # Do not block startup on the database: the process comes up, /health/ready reports 503
    # until the database answers, and pool_pre_ping reconnects once it is back.
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        logger.info("Database reachable")
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Database not reachable at startup; readiness will report unavailable",
            extra={"event": "db.unavailable", "error_type": type(exc).__name__},
        )
    yield
    logger.info("API shutting down")
    await engine.dispose()


def create_app() -> FastAPI:
    configure_logging(
        service=settings.service_name,
        environment=settings.app_env,
        level="DEBUG" if settings.debug else settings.log_level,
        fmt=settings.log_format,
    )

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url="/redoc" if settings.app_env != "production" else None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=(
            r"https?://(localhost|127\.0\.0\.1)(:\d+)?"
            if settings.app_env == "development"
            else None
        ),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )
    # Outermost: sees every request, including CORS preflights and errors.
    app.add_middleware(RequestContextMiddleware, slow_request_ms=settings.slow_request_ms)

    app.add_exception_handler(AppException, app_exception_handler)
    app.add_exception_handler(IntegrityError, integrity_error_handler)
    app.add_exception_handler(OperationalError, database_error_handler)
    app.add_exception_handler(DBAPIError, database_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.include_router(api_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
