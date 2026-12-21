"""Fixtures for worker integration tests."""

from collections.abc import AsyncIterator

import pytest_asyncio
from common.config import NatsSettings
from common.nats_queue import NatsQueue
from pytest_nats import GitHub, NatsServer, nats_server_fixture

nats_server = nats_server_fixture(GitHub("2.12.15"), jetstream=True)


@pytest_asyncio.fixture
async def queue(nats_server: NatsServer) -> AsyncIterator[NatsQueue]:
    queue = NatsQueue(NatsSettings(url=nats_server.url))
    try:
        await queue.startup()
        yield queue
    finally:
        if queue.nats and not queue.nats.is_closed:
            await queue.close()
