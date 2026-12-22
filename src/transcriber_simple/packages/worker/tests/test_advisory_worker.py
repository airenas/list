"""Integration tests for exhausted JetStream deliveries."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from common.models import ErrorCode, JobStatus, QueueName, StreamName
from common.nats_queue import NatsQueue
from common.worker.config import Settings, WorkerSettings
from nats.js.api import ConsumerConfig
from nats.js.errors import NotFoundError
from worker.advisory_worker import MAX_DELIVERIES_TYPE, AdvisoryWorker
from worker.start_worker import StartWorker


async def exhaust_message(queue: NatsQueue, job_id: str):
    await queue.start_job(job_id, "audio.wav", {})
    sub = await queue.js.pull_subscribe(
        QueueName.START.value,
        durable="crashed-worker",
        stream=StreamName.JOBS.value,
        config=ConsumerConfig(ack_wait=0.1, max_deliver=1),
    )
    msg = (await sub.fetch(1, timeout=2))[0]
    return sub, msg


async def wait_for_advisory(queue: NatsQueue):
    subject = "$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.JOBS.crashed-worker"
    async with asyncio.timeout(10):
        while True:
            try:
                return await queue.js.get_msg(
                    StreamName.ADVISORIES.value, subject=subject
                )
            except NotFoundError:
                await asyncio.sleep(0.05)


async def wait_for_message_deletion(queue: NatsQueue, sequence: int):
    async with asyncio.timeout(10):
        while True:
            try:
                await queue.js.get_msg(StreamName.JOBS.value, seq=sequence)
            except NotFoundError:
                return
            await asyncio.sleep(0.05)


async def run_advisory_until_deleted(queue: NatsQueue, sequence: int):
    settings = Settings(nats=queue.settings, worker=WorkerSettings(retry_delay=0))
    worker = AdvisoryWorker(settings, queue, "advisory-test")
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        await wait_for_message_deletion(queue, sequence)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)


@pytest.mark.parametrize("saved_error", [None, "transcription failed"])
async def test_crashed_worker_advisory_is_retried_and_job_can_recover(
    queue: NatsQueue, monkeypatch: pytest.MonkeyPatch, saved_error: str | None
):
    sub, msg = await exhaust_message(queue, "crashed-job")
    try:
        if saved_error:
            await queue.set_tmp_error("crashed-job", saved_error)
        await wait_for_advisory(queue)

        original = queue.set_exhausted_job_error
        attempts = 0

        async def fail_once(job_id, error):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("temporary storage failure")
            return await original(job_id, error)

        monkeypatch.setattr(queue, "set_exhausted_job_error", fail_once)
        await run_advisory_until_deleted(queue, msg.metadata.sequence.stream)

        job = await queue.get_job("crashed-job")
        assert attempts == 2
        assert job.error_code == ErrorCode.SERVICE_ERROR
        assert job.error == (
            saved_error
            or "Delivery limit exceeded for jobs.start (consumer crashed-worker)"
        )

        await queue.set_job_status("crashed-job", JobStatus.TR_TRANSCRIPTION)
        job = await queue.get_job("crashed-job")
        assert job.error_code is None
        assert job.status == JobStatus.TR_TRANSCRIPTION
    finally:
        await sub.unsubscribe()


@pytest.mark.parametrize("terminal", ["completed", "error"])
async def test_advisory_does_not_replace_terminal_job(queue: NatsQueue, terminal: str):
    sub, msg = await exhaust_message(queue, "terminal-job")
    try:
        await wait_for_advisory(queue)
        if terminal == "completed":
            await queue.set_job_status("terminal-job", JobStatus.COMPLETED, 100)
        else:
            await queue.set_job_error(
                "terminal-job", ErrorCode.WRONG_FORMAT, "invalid audio"
            )

        await run_advisory_until_deleted(queue, msg.metadata.sequence.stream)
        job = await queue.get_job("terminal-job")
        if terminal == "completed":
            assert job.status == JobStatus.COMPLETED
            assert job.error_code is None
        else:
            assert job.error_code == ErrorCode.WRONG_FORMAT
            assert job.error == "invalid audio"
    finally:
        await sub.unsubscribe()


async def test_exhausted_error_does_not_overwrite_concurrent_completion(
    queue: NatsQueue, monkeypatch: pytest.MonkeyPatch
):
    await queue.start_job("concurrent-job", "audio.wav", {})
    update = queue.jobs_kv.update
    attempts = 0

    async def complete_before_update(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        await queue.set_job_status("concurrent-job", JobStatus.COMPLETED, 100)
        return await update(*args, **kwargs)

    monkeypatch.setattr(queue.jobs_kv, "update", complete_before_update)
    assert not await queue.set_exhausted_job_error("concurrent-job", "delivery failed")
    job = await queue.get_job("concurrent-job")
    assert attempts == 1
    assert job.status == JobStatus.COMPLETED
    assert job.error_code is None


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json",
        b"\xff",
        b"[]",
        b"{}",
        json.dumps(
            {
                "type": MAX_DELIVERIES_TYPE,
                "stream": "JOBS",
                "stream_seq": True,
                "consumer": "crashed-worker",
            }
        ).encode(),
        json.dumps(
            {"type": MAX_DELIVERIES_TYPE, "stream": "JOBS", "stream_seq": 1}
        ).encode(),
    ],
)
async def test_invalid_advisory_is_acknowledged(queue: NatsQueue, payload: bytes):
    subject = "$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.JOBS.crashed-worker"
    published = await queue.js.publish(subject, payload)
    worker = AdvisoryWorker(Settings(nats=queue.settings), queue, "advisory-test")
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        async with asyncio.timeout(10):
            while True:
                try:
                    info = await queue.js.consumer_info(
                        StreamName.ADVISORIES.value, "advisory-test"
                    )
                except NotFoundError:
                    await asyncio.sleep(0.05)
                    continue
                if info.ack_floor.stream_seq >= published.seq:
                    break
                await asyncio.sleep(0.05)
        assert info.num_ack_pending == 0
        assert info.num_redelivered == 0
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)


@pytest.mark.parametrize(
    ("subject", "data"),
    [
        ("jobs.unknown", b"malformed-job"),
        (QueueName.START.value, b""),
        (QueueName.START.value, b"\xff"),
    ],
)
async def test_invalid_job_message_is_retained_and_advisory_acknowledged(
    queue: NatsQueue, monkeypatch: pytest.MonkeyPatch, subject: str, data: bytes
):
    sub, msg = await exhaust_message(queue, "malformed-job")
    try:
        advisory = await wait_for_advisory(queue)
        sequence = msg.metadata.sequence.stream
        get_msg = queue.js.get_msg

        async def invalid_job_message(stream, *args, **kwargs):
            if stream == StreamName.JOBS.value and kwargs.get("seq") == sequence:
                return SimpleNamespace(subject=subject, data=data)
            return await get_msg(stream, *args, **kwargs)

        monkeypatch.setattr(queue.js, "get_msg", invalid_job_message)
        worker = AdvisoryWorker(Settings(nats=queue.settings), queue, "advisory-test")
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop))
        try:
            async with asyncio.timeout(10):
                while True:
                    try:
                        info = await queue.js.consumer_info(
                            StreamName.ADVISORIES.value, "advisory-test"
                        )
                    except NotFoundError:
                        await asyncio.sleep(0.05)
                        continue
                    if info.ack_floor.stream_seq >= advisory.seq:
                        break
                    await asyncio.sleep(0.05)
            assert info.num_ack_pending == 0
            assert info.num_redelivered == 0
            original = await get_msg(StreamName.JOBS.value, seq=sequence)
            assert original.data == b"malformed-job"
            job = await queue.get_job("malformed-job")
            assert job.error_code is None
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=5)
    finally:
        await sub.unsubscribe()


async def test_failed_error_update_leaves_message_for_advisory(
    queue: NatsQueue, monkeypatch: pytest.MonkeyPatch
):
    sub, msg = await exhaust_message(queue, "storage-failure")
    settings = Settings(nats=queue.settings, worker=WorkerSettings(max_redeliver=1))
    worker = StartWorker(settings, queue)

    async def fail_processing(job):
        raise RuntimeError("processing failed")

    async def fail_error_update(*args, **kwargs):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(worker, "_process", fail_processing)
    monkeypatch.setattr(queue, "set_job_error", fail_error_update)
    try:
        with pytest.raises(RuntimeError, match="storage unavailable"):
            await worker._handle(msg)

        await wait_for_advisory(queue)
        await run_advisory_until_deleted(queue, msg.metadata.sequence.stream)
        job = await queue.get_job("storage-failure")
        assert job.error_code == ErrorCode.SERVICE_ERROR
        assert "Delivery limit exceeded" in job.error
    finally:
        await sub.unsubscribe()
