"""Tests for NATS connection and bucket initialization."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import nats
import pytest
from common.config import NatsSettings
from common.nats_queue import NatsQueue
from nats.js.errors import BucketNotFoundError


async def test_startup_connects_and_initializes_resources(monkeypatch):
    client = MagicMock()
    client.connect = AsyncMock()
    client.close = AsyncMock()
    js = client.jetstream.return_value
    js.object_store = AsyncMock()
    js.key_value = AsyncMock()
    js.add_stream = AsyncMock()
    monkeypatch.setattr(nats, "NATS", lambda: client)
    settings = NatsSettings()
    queue = NatsQueue(settings)

    assert await queue.startup() is queue

    client.connect.assert_awaited_once_with(
        settings.url, user=settings.user, password=settings.password
    )
    assert js.object_store.await_count == 2
    js.key_value.assert_awaited_once()
    js.add_stream.assert_awaited_once()
    client.close.assert_not_awaited()


async def test_startup_connection_timeout_closes_client(monkeypatch):
    async def connect(*args, **kwargs):
        await asyncio.sleep(10)

    client = MagicMock()
    client.connect = AsyncMock(side_effect=connect)
    client.close = AsyncMock()
    monkeypatch.setattr(nats, "NATS", lambda: client)
    monkeypatch.setattr("common.nats_queue.NATS_CONNECT_TIMEOUT", 0.01)
    queue = NatsQueue(NatsSettings())

    with pytest.raises(TimeoutError, match="NATS connection timed out"):
        await queue.startup()

    client.close.assert_awaited_once()
    assert queue.nats is None


async def test_startup_cancellation_closes_client(monkeypatch):
    connecting = asyncio.Event()

    async def connect(*args, **kwargs):
        connecting.set()
        await asyncio.Event().wait()

    client = MagicMock()
    client.connect = AsyncMock(side_effect=connect)
    client.close = AsyncMock()
    monkeypatch.setattr(nats, "NATS", lambda: client)
    queue = NatsQueue(NatsSettings())
    task = asyncio.create_task(queue.startup())
    await connecting.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    client.close.assert_awaited_once()
    assert queue.nats is None


@pytest.mark.parametrize(
    ("initializer", "lookup", "create"),
    [
        ("_init_store", "object_store", "create_object_store"),
        ("_init_kv", "key_value", "create_key_value"),
    ],
)
async def test_bucket_creation_only_for_missing_bucket(initializer, lookup, create):
    queue = NatsQueue(NatsSettings())
    queue.js = MagicMock()
    lookup_mock = AsyncMock(side_effect=BucketNotFoundError())
    create_mock = AsyncMock()
    setattr(queue.js, lookup, lookup_mock)
    setattr(queue.js, create, create_mock)

    await getattr(queue, initializer)("test", 60)
    create_mock.assert_awaited_once()

    create_mock.reset_mock()
    lookup_mock.side_effect = RuntimeError("access denied")
    with pytest.raises(RuntimeError, match="access denied"):
        await getattr(queue, initializer)("test", 60)
    create_mock.assert_not_awaited()

    lookup_mock.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await getattr(queue, initializer)("test", 60)
    create_mock.assert_not_awaited()
