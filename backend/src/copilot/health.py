"""Liveness and readiness endpoints."""

import asyncio
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel

from copilot.database import DatabasePool, get_pool

logger = logging.getLogger(__name__)

# Hard limit for the whole check. The pool gives up slightly earlier, so that
# the log can say that no connection was available.
CHECK_TIMEOUT_SECONDS = 2.0
CONNECTION_TIMEOUT_SECONDS = 1.5

router = APIRouter(prefix="/health", tags=["health"])


class Health(BaseModel):
    status: Literal["ok", "unavailable"]


@router.get("/live")
async def live() -> Health:
    """Report that the process is running. Never touches the database."""
    return Health(status="ok")


@router.get("/ready", responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": Health}})
async def ready(pool: Annotated[DatabasePool, Depends(get_pool)], response: Response) -> Health:
    """Report whether the database can serve requests. The cause of a failure is only logged."""
    if await _database_is_ready(pool):
        return Health(status="ok")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Health(status="unavailable")


async def _database_is_ready(pool: DatabasePool) -> bool:
    task = asyncio.create_task(_vector_is_installed(pool))
    # asyncio.wait returns on time even if the query is stuck. asyncio.timeout
    # would also wait for psycopg to cancel the query, which can take 5 seconds
    # or more when the server does not respond.
    done, _ = await asyncio.wait({task}, timeout=CHECK_TIMEOUT_SECONDS)
    if not done:
        task.add_done_callback(_discard_result)
        task.cancel()
        logger.error("Readiness check got no answer in %s seconds", CHECK_TIMEOUT_SECONDS)
        return False

    error = task.exception()
    if error is not None:
        logger.error("Readiness check failed: %s: %s", type(error).__name__, error)
        return False
    if not task.result():
        logger.error("Readiness check failed: the vector extension is not installed")
        return False
    return True


async def _vector_is_installed(pool: DatabasePool) -> bool:
    async with pool.connection(timeout=CONNECTION_TIMEOUT_SECONDS) as connection:
        cursor = await connection.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        return await cursor.fetchone() is not None


def _discard_result(task: asyncio.Task[bool]) -> None:
    """Collect the late error of an abandoned check, which was already logged."""
    if not task.cancelled():
        task.exception()
