"""Tests for NATS connection and bucket initialization."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import nats
import pytest
from common.config import NatsSettings
from common.models import QueueName, Results, StreamName
from common.nats_queue import NatsQueue
from nats.js.errors import BucketNotFoundError
from pytest_nats import GitHub, NatsServer, nats_server_fixture

nats_server = nats_server_fixture(GitHub("2.12.15"), jetstream=True)


async def test_startup_connects_and_initializes_resources(nats_server: NatsServer):
    settings = NatsSettings(url=nats_server.url)
    queue = NatsQueue(settings)

    try:
        assert await queue.startup() is queue
        assert queue.nats is not None and queue.nats.is_connected
        await queue.nats.flush(timeout=1)
        assert await queue.js.object_store(bucket=settings.audio_bucket)
        assert await queue.js.object_store(bucket=settings.results_bucket)
        assert await queue.js.key_value(bucket=settings.jobs_bucket)
        jobs_stream = await queue.js.stream_info(StreamName.JOBS.value)
        assert set(jobs_stream.config.subjects) == set(QueueName.all())
        await queue.js.stream_info(StreamName.ADVISORIES.value)
    finally:
        await queue.close()


async def test_connected_reports_connection_state(nats_server: NatsServer):
    queue = NatsQueue(NatsSettings(url=nats_server.url))

    assert not await queue.connected()
    try:
        await queue.startup()
        assert await queue.connected()
    finally:
        await queue.close()
    assert not await queue.connected()


async def test_save_and_retrieve_result_file(nats_server: NatsServer):
    queue = NatsQueue(NatsSettings(url=nats_server.url))
    job_id = "job-1"
    result = Results.RESULT_TXT
    text = "Transcription: labas, pasauli!"

    try:
        await queue.startup()
        assert await queue.get_file(job_id, result) is None
        assert await queue.get_txt(job_id, result) is None
        assert not await queue.result_exists(job_id, result)

        assert await queue.save_result_file(text, job_id, result) == job_id
        assert await queue.result_exists(job_id, result)
        assert await queue.get_file(job_id, result) == text.encode()
        assert await queue.get_txt(job_id, result) == text
        assert await queue.get_txt("other-job", result) is None
        assert await queue.get_txt(job_id, Results.RESULT_FINAL_TXT) is None
    finally:
        await queue.close()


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
