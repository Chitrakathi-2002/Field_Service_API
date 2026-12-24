"""Block until the database accepts connections (or give up), for container start-up.

    python -m scripts.wait_for_db [--timeout 60]

``depends_on: condition: service_healthy`` already orders start-up; this covers the gap where
PostgreSQL reports healthy but is still finishing recovery, and managed databases in
production that compose cannot health-check. Exit code 0 when reachable, 1 on timeout.
"""

import argparse
import asyncio
import logging
import sys
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.logging import configure_logging

logger = logging.getLogger("scripts.wait_for_db")


async def wait(timeout: float) -> bool:
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    deadline = time.monotonic() + timeout
    delay = 0.5
    try:
        while True:
            try:
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                logger.info("Database is reachable")
                return True
            except Exception as exc:  # noqa: BLE001
                if time.monotonic() >= deadline:
                    logger.error(
                        "Database still unreachable; giving up",
                        extra={"error_type": type(exc).__name__, "timeout_s": timeout},
                    )
                    return False
                logger.warning(
                    "Database not reachable yet; retrying in %.1fs",
                    delay,
                    extra={"error_type": type(exc).__name__},
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    configure_logging(
        service=settings.service_name,
        environment=settings.app_env,
        level=settings.log_level,
        fmt=settings.log_format,
    )
    sys.exit(0 if asyncio.run(wait(args.timeout)) else 1)


if __name__ == "__main__":
    main()
