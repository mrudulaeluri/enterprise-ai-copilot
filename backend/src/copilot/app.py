"""FastAPI application."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from copilot import health
from copilot.config import Settings
from copilot.database import create_pool


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Settings are read from the environment by default."""
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # At INFO the pool logs every connection it lends out.
    logging.getLogger("psycopg.pool").setLevel(max(logging.WARNING, logging.root.level))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool = create_pool(settings)
        # Connect in the background, so the API starts even if the database is down.
        await pool.open(wait=False)
        app.state.pool = pool
        try:
            yield
        finally:
            await pool.close()

    app = FastAPI(title="Larkfield Logistics assistant", lifespan=lifespan)
    app.include_router(health.router)
    return app
