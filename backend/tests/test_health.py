"""Unit tests for the health endpoints. None of them needs a database."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from copilot import health
from copilot.app import create_app
from copilot.config import Settings
from copilot.database import get_pool

INTERNAL_DETAIL = "connection to db.internal failed for user copilot_app"


class FakePool:
    """Stands in for the connection pool and its connections."""

    def __init__(
        self, row: tuple[int] | None = (1,), error: Exception | None = None, delay: float = 0
    ) -> None:
        self.row = row
        self.error = error
        self.delay = delay
        self.uses = 0

    @asynccontextmanager
    async def connection(self, timeout: float) -> AsyncIterator["FakePool"]:
        self.uses += 1
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        yield self

    async def execute(self, query: str) -> "FakePool":
        return self

    async def fetchone(self) -> tuple[int] | None:
        return self.row


@pytest.fixture
def client() -> Iterator[TestClient]:
    """An API whose real pool points at a port where nothing listens."""
    with TestClient(create_app(Settings(db_port=1))) as test_client:
        yield test_client


def use_pool(client: TestClient, pool: FakePool) -> None:
    app: Any = client.app
    app.dependency_overrides[get_pool] = lambda: pool


def test_live_never_uses_the_database(client: TestClient) -> None:
    pool = FakePool()
    use_pool(client, pool)

    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert pool.uses == 0


def test_ready_when_the_database_is_available(client: TestClient) -> None:
    use_pool(client, FakePool())

    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_starts_and_stays_live_without_a_database(client: TestClient) -> None:
    assert client.get("/health/live").status_code == 200

    # Without its own limit the pool would wait for 30 seconds. The room is for a busy computer.
    assert health.CONNECTION_TIMEOUT_SECONDS < health.CHECK_TIMEOUT_SECONDS <= 2
    started = time.monotonic()
    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert time.monotonic() - started < 25


def test_failure_is_logged_but_not_returned(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    use_pool(client, FakePool(error=psycopg.OperationalError(INTERNAL_DETAIL)))

    with caplog.at_level(logging.ERROR):
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert INTERNAL_DETAIL not in str(response.headers)
    assert INTERNAL_DETAIL in caplog.text


def test_not_ready_without_the_vector_extension(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    use_pool(client, FakePool(row=None))

    with caplog.at_level(logging.ERROR):
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert "vector extension is not installed" in caplog.text


def test_stuck_database_is_abandoned_on_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.1)
    use_pool(client, FakePool(delay=3600))

    started = time.monotonic()
    response = client.get("/health/ready")

    assert response.status_code == 503
    assert time.monotonic() - started < 60  # It is abandoned long before the hour is over.
