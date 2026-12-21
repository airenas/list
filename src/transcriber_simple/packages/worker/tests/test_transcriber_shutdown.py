"""Shutdown behavior with a real NATS subscription."""

import asyncio

import pytest
from common.models import StreamName
from common.nats_queue import NatsQueue
from common.worker.config import Settings
from worker.start_worker import StartWorker


@pytest.mark.parametrize("cancel", [False, True])
async def test_worker_unsubscribes_on_shutdown(
    queue: NatsQueue, monkeypatch, cancel: bool
):
    entered = asyncio.Event()
    release = asyncio.Event()
    stop = asyncio.Event()
    worker = StartWorker(Settings(nats=queue.settings), queue, name="shutdown-test")

    async def process(job):
        entered.set()
        await release.wait()
        return {}

    monkeypatch.setattr(worker, "_process", process)
    await queue.start_job("shutdown-job", "audio.wav", {})
    task = asyncio.create_task(worker.run(stop))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            stop.set()
            assert not task.done()
            release.set()
            await asyncio.wait_for(task, timeout=5)

        await queue.nats.flush(timeout=1)
        info = await queue.js.consumer_info(StreamName.JOBS.value, worker.name)
        assert info.num_ack_pending == (1 if cancel else 0)
        assert await queue.connected()
        await asyncio.wait_for(queue.nats.drain(), timeout=2)
    finally:
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
